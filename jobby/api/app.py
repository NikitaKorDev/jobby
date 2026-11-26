"""FastAPI backend.

All routes live under /api and return JSON; errors are ``{"detail": "<message>"}``.
The built SPA (web/dist) is served at / with an index.html fallback for client
routes, when it exists.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Config
from ..data.store import PROCESSED, ListingFilter, Store
from ..online import GONE, INCONCLUSIVE, check_online
from ..tailor.worker import ResumeWorker, TailorFn, make_tailor_fn

log = logging.getLogger("jobby.api")

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# run_meta key the batch runner writes its last-run summary (JSON object) under.
LAST_RUN_META_KEY = "last_run"
MAX_PAGE_SIZE = 500

OnlineCheck = Callable[[str], "tuple[str, str]"]

LISTING_FIELDS = (
    "job_id", "title", "company", "board", "url", "city", "work_mode", "seniority",
    "chance", "reasoning", "role_summary", "missing_required", "processed_at", "date_posted",
)
# Filter values the Review page sends; "unknown" means not stated (store.UNKNOWN).
WorkModeFilter = Literal["remote", "hybrid", "office", "unknown"]
SeniorityFilter = Literal["intern", "junior", "mid", "senior", "lead", "expert", "manager", "unknown"]
QUEUE_FIELDS = ("job_id", "status", "company", "title", "url", "file_name", "error", "attempts", "updated_at")
APPLICATION_FIELDS = ("job_id", "company", "title", "url", "file_name", "applied_at", "outcome", "outcome_at")


class ApplyBody(BaseModel):
    force: bool = False


class OutcomeBody(BaseModel):
    outcome: Literal["rejected", "accepted", "no_response"]


def _file_name(path: Any) -> str | None:
    return Path(str(path)).name if path else None


def _listing(row: dict[str, Any], cfg: Config) -> dict[str, Any]:
    item = {key: row.get(key) for key in LISTING_FIELDS}
    item["missing_required"] = list(row.get("missing_required") or [])
    item["origin"] = cfg.search.origin(row.get("board"))
    return item


def _queue_item(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["file_name"] = _file_name(row.get("file_path"))
    return {key: data.get(key) for key in QUEUE_FIELDS}


def _application(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["file_name"] = _file_name(row.get("file_path"))
    return {key: data.get(key) for key in APPLICATION_FIELDS}


def _delete_files(paths: list[str]) -> None:
    for path in paths:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("could not delete %s: %s", path, exc)


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for error in exc.errors():
        loc = ".".join(str(item) for item in error.get("loc", ()) if item != "body")
        parts.append(f"{loc}: {error.get('msg')}" if loc else str(error.get("msg")))
    return "; ".join(parts) or "invalid request"


def create_app(
    cfg: Config,
    store: Store,
    *,
    start_worker: bool = True,
    start_bot: bool = True,
    online_check: OnlineCheck | None = None,
    tailor_fn: TailorFn | None = None,
    dist_dir: str | Path | None = None,
) -> FastAPI:
    """Build the app. ``online_check`` / ``tailor_fn`` are injectable for tests."""
    check = online_check or (
        lambda url: check_online(
            url, timeout_s=cfg.online_check.timeout_s, user_agent=cfg.online_check.user_agent
        )
    )
    worker = ResumeWorker(store, tailor_fn or make_tailor_fn(cfg, store))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        recovered = store.recover_stuck_resumes()
        if recovered:
            log.info("re-queued %d resume(s) left generating by the previous run", recovered)
        if start_worker:
            worker.start()

        bot_runner = None
        if start_bot and cfg.telegram.enabled:
            if cfg.telegram.token:
                try:
                    from ..bot import BotRunner

                    bot_runner = BotRunner(cfg)
                    await bot_runner.start()
                    app.state.bot_runner = bot_runner
                except Exception:  # noqa: BLE001 - the web UI must still start
                    log.exception("could not start the Telegram bot; continuing without it")
                    bot_runner = None
            else:
                log.info(
                    "Telegram bot is enabled but JOBBY_TELEGRAM_TOKEN is not set; "
                    "the web UI is running without phone control"
                )
        try:
            yield
        finally:
            if bot_runner is not None:
                await bot_runner.stop()
            worker.stop()

    app = FastAPI(title="Jobby", lifespan=lifespan)
    app.state.worker = worker
    app.state.store = store
    app.state.cfg = cfg

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": _validation_message(exc)})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=getattr(exc, "headers", None))

    @app.exception_handler(Exception)
    async def _server_error(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": f"internal error: {type(exc).__name__}: {exc}"})

    # -- stats ---------------------------------------------------------------
    @app.get("/api/stats")
    def stats() -> dict[str, Any]:
        last_run = store.meta_json(LAST_RUN_META_KEY)
        return {"counts": store.counts(), "last_run": last_run if isinstance(last_run, dict) else None}

    # -- page 1: processed listings -------------------------------------------
    @app.get("/api/listings")
    def listings(
        limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
        offset: int = Query(0, ge=0),
        origin: Literal["foreign", "polish"] | None = None,
        board: list[str] | None = Query(None),
        work_mode: WorkModeFilter | None = None,
        seniority: SeniorityFilter | None = None,
        q: str | None = Query(None, max_length=200),
        min_chance: int | None = Query(None, ge=0, le=100),
        sort: Literal["fit", "newest"] = "fit",
    ) -> dict[str, Any]:
        filters = ListingFilter(
            origin=origin,
            polish_boards=cfg.search.polish_boards,
            boards=tuple(name for name in board or () if name.strip()),
            work_mode=work_mode,
            seniority=seniority,
            query=q,
            min_chance=min_chance,
        )
        rows = store.worth_it_listings(limit=limit, offset=offset, filters=filters, sort=sort)
        # total counts the filtered set (worth_it = yes and status processed).
        return {"items": [_listing(row, cfg) for row in rows], "total": store.count_worth_it(filters)}

    @app.get("/api/listings/facets")
    def listing_facets() -> dict[str, Any]:
        """What the Review page can filter by, with counts over all listings to review."""
        return store.worth_it_facets(cfg.search.polish_boards)

    @app.post("/api/listings/{job_id:path}/reject")
    def reject(job_id: str) -> dict[str, Any]:
        if store.state(job_id) is None:
            raise HTTPException(404, f"unknown listing {job_id}")
        _delete_files(store.reject(job_id))
        return {"ok": True}

    @app.post("/api/listings/{job_id:path}/apply")
    def apply(job_id: str, body: ApplyBody | None = Body(default=None)) -> dict[str, Any]:
        force = bool(body and body.force)
        state = store.state(job_id)
        result = store.result(job_id)
        if state is None:
            raise HTTPException(404, f"unknown listing {job_id}")
        if state != PROCESSED:
            raise HTTPException(409, f"listing is {state}; only processed listings can be applied to")
        if result is None:
            raise HTTPException(409, "listing has no stored result (it is waiting to be re-evaluated)")
        url = result.get("url")
        if force:
            detail = "queued without a new online check (confirmed after an inconclusive check)"
        else:
            verdict, detail = check(url) if url else (INCONCLUSIVE, "the listing has no URL to check")
            if verdict == GONE:
                _delete_files(store.reject(job_id))
                return {"result": "gone", "detail": f"The listing is no longer online: {detail}. It was removed."}
            if verdict == INCONCLUSIVE:
                return {"result": "inconclusive", "detail": f"Could not confirm the listing is online: {detail}."}
        store.queue_resume(job_id=job_id, company=result.get("company"), title=result.get("title"), url=url)
        worker.wake()
        return {"result": "queued", "detail": detail}

    # -- page 2: queue -----------------------------------------------------------
    @app.get("/api/queue")
    def queue() -> dict[str, Any]:
        return {"items": [_queue_item(row) for row in store.queue_rows()]}

    @app.post("/api/queue/{job_id:path}/retry")
    def retry(job_id: str) -> dict[str, Any]:
        ok = store.retry_resume(job_id)
        if ok:
            worker.wake()
        return {"ok": ok}

    @app.get("/api/resumes/{job_id:path}/file")
    def resume_file(job_id: str) -> FileResponse:
        row = store.resume(job_id)
        if row is None or not row.get("file_path"):
            raise HTTPException(404, "no tailored resume for this listing")
        path = Path(str(row["file_path"]))
        if not path.is_file():
            raise HTTPException(404, f"resume file is missing on disk: {path.name}")
        return FileResponse(path, media_type=DOCX_MEDIA_TYPE, filename=path.name)

    @app.post("/api/listings/{job_id:path}/applied")
    def applied(job_id: str) -> dict[str, Any]:
        return {"ok": store.mark_applied(job_id)}

    # -- page 3: applications ------------------------------------------------------
    @app.get("/api/applications")
    def applications() -> dict[str, Any]:
        return {"items": [_application(row) for row in store.applications()]}

    @app.post("/api/applications/{job_id:path}/outcome")
    def outcome(job_id: str, body: OutcomeBody) -> dict[str, Any]:
        return {"ok": store.set_outcome(job_id, body.outcome)}

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def api_not_found(rest: str) -> None:
        raise HTTPException(404, f"no such API route: /api/{rest}")

    _mount_spa(app, Path(dist_dir) if dist_dir is not None else Path(cfg.project_dir) / "web" / "dist")
    return app


def _mount_spa(app: FastAPI, dist: Path) -> None:
    if not (dist / "index.html").is_file():
        log.info("web UI not built (%s missing); serving the API only", dist / "index.html")
        return
    root = dist.resolve()
    index = root / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_relative_to(root) and candidate.is_file():
            return FileResponse(candidate)
        # Relative asset URLs requested from a nested client route (/a/b/assets/x.js).
        if "assets/" in full_path:
            asset = (root / "assets" / full_path.split("assets/", 1)[1]).resolve()
            if asset.is_relative_to(root) and asset.is_file():
                return FileResponse(asset)
        last = full_path.rsplit("/", 1)[-1]
        if "." in last:  # a missing file, not a client route
            raise HTTPException(404, f"not found: /{full_path}")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
