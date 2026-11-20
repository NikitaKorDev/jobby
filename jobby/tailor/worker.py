"""Background resume worker.

One daemon thread, one job at a time (Ollama on this laptop runs one request
at a time). It claims the oldest queued entry, tailors it and marks it ready
or failed. When the queue is empty it sleeps until ``wake()`` is called (the
API calls it after queueing) or ``poll_s`` passes.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable

from ..config import Config, ConfigError
from ..data.store import GENERATING, Store
from ..ollama_client import OllamaError, chat
from .tailor import ChatFn, listing_context, tailor_resume

log = logging.getLogger("jobby.tailor.worker")

TailorFn = Callable[[dict[str, Any]], "str | Path"]


def make_tailor_fn(
    cfg: Config,
    store: Store,
    *,
    chat_fn: ChatFn = chat,
    base_url: str | None = None,
    out_dir: Path | None = None,
) -> TailorFn:
    """The production tailor function: DuckDB description + Ollama + guard.

    ``base_url`` skips Ollama URL resolution (tests pass a stub ``chat_fn``).
    """
    cached_url: list[str] = [base_url] if base_url else []
    fixed_url = base_url is not None

    def tailor_job(job: dict[str, Any]) -> Path:
        job_id = str(job["job_id"])
        stored = store.result(job_id)
        description, technologies, origin = listing_context(cfg, job_id, stored)
        if not description.strip():
            raise RuntimeError("no job description available (source DB and stored result are empty)")
        company = job.get("company") or (stored or {}).get("company")
        title = job.get("title") or (stored or {}).get("title")
        if not cached_url:
            from ..config import resolve_ollama_url

            cached_url.append(resolve_ollama_url(cfg))
        try:
            result = tailor_resume(
                cfg,
                job_id=job_id,
                company=company,
                title=title,
                description=description,
                technologies=technologies,
                out_dir=out_dir,
                chat_fn=chat_fn,
                base_url=cached_url[0],
            )
        except (OllamaError, ConfigError):
            if not fixed_url:
                cached_url.clear()  # re-resolve next time (Ollama restarted, IP changed)
            raise
        log.info("%s: description from %s", job_id, origin)
        return result.path

    return tailor_job


class ResumeWorker:
    def __init__(self, store: Store, tailor_fn: TailorFn, *, poll_s: float = 2.0, name: str = "jobby-resume-worker") -> None:
        self.store = store
        self.tailor_fn = tailor_fn
        self.poll_s = poll_s
        self.name = name
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- control -------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Ask the loop to end. A model call in progress is not interrupted; the
        thread is a daemon and recover_stuck_resumes() re-queues its job on the
        next start."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def wake(self) -> None:
        self._wake.set()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- work ----------------------------------------------------------------
    def run_once(self) -> bool:
        """Process one queued entry. Returns False when the queue was empty."""
        job = self.store.claim_next_resume()
        if job is None:
            return False
        job_id = str(job["job_id"])
        log.info("%s: generating tailored resume (attempt %s)", job_id, job.get("attempts"))
        try:
            path = Path(self.tailor_fn(job))
        except Exception as exc:  # noqa: BLE001 - every failure must reach the UI
            log.exception("%s: tailoring failed", job_id)
            if self._still_generating(job_id):
                self.store.fail_resume(job_id, f"{type(exc).__name__}: {exc}")
            return True
        # finish_resume only succeeds while the entry is still generating, so a
        # reject that lands mid-generation can never be undone here.
        if self.store.finish_resume(job_id, str(path)):
            log.info("%s: ready -> %s", job_id, path)
        else:
            # Rejected (or otherwise changed) while generating: discard the file.
            log.info("%s: listing changed while generating; discarding %s", job_id, path.name)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.warning("could not delete %s", path)
        return True

    def _still_generating(self, job_id: str) -> bool:
        row = self.store.resume(job_id)
        return row is not None and row.get("status") == GENERATING and self.store.state(job_id) == GENERATING

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once()
            except Exception:  # noqa: BLE001 - store errors must not kill the thread
                log.exception("resume worker iteration failed")
                worked = False
            if worked:
                continue
            self._wake.wait(self.poll_s)
            self._wake.clear()
