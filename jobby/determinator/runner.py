"""The batch.

1. Load the resume tags; if they gained a technology, re-decide the listings
   that were rejected only because it was missing (no model call).
2. Rank every current listing (jobby/search) and store the index.
3. Evaluate the remaining listings in search order (foreign boards first, then
   newest first; see jobby/search/index.order_key): rules first, the model only
   when the rules alone cannot say no. Each result is saved immediately, so
   Ctrl+C loses nothing and the next run continues where this one stopped.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from typing import Any, Callable

from ..config import Config, load_criteria, resolve_ollama_url
from ..data.duck import Listing, Source
from ..data.store import EVAL_FAILED, EVAL_OK, EVAL_RULES_ONLY, EVAL_SKIPPED_TOO_LONG, Store, utcnow
from ..ollama_client import chat
from ..search.index import Features, Ranked, rank
from ..tags import load_tags
from . import extract as extraction
from .decide import Decision, Facts, decide, missing_required
from .resume_tags import known_technologies, tags_hash
from .tech_model import TechModel, TechModelError

Log = Callable[[str], None]


def facts_from_features(f: Features) -> Facts:
    return Facts(
        title=f.title,
        required_board=f.techs_required,
        nice_board=f.techs_nice,
        techs_all=f.techs_all,
        techs_title=f.techs_title,
        levels=f.levels,
        levels_source=f.levels_source,
        work_mode=f.work_mode,
        work_mode_source=f.work_mode_source,
        years_text=f.years,
    )


def _save(
    store: Store,
    listing: Listing | None,
    stored: dict[str, Any] | None,
    *,
    job_id: str,
    decision: Decision | None,
    facts: Facts | None,
    known: list[str],
    model: str | None,
    tags_digest: str,
    eval_status: str,
    note: str | None,
    search: Ranked | None,
) -> bool:
    base = stored or {}
    return store.save_result(
        job_id=job_id,
        board=listing.board if listing else base.get("board"),
        title=listing.title if listing else base.get("title"),
        company=listing.company if listing else base.get("company"),
        url=listing.url if listing else base.get("url"),
        description_chars=listing.description_chars if listing else int(base.get("description_chars") or 0),
        worth_it=decision.worth_it if decision else None,
        chance=decision.chance if decision else None,
        reasoning=decision.reasoning if decision else note,
        missing_required=decision.missing_required if decision else [],
        known_tags=known,
        model=model,
        prompt_version=extraction.PROMPT_VERSION,
        tags_hash=tags_digest,
        eval_status=eval_status,
        note=note,
        city=listing.city if listing else base.get("city"),
        work_mode=decision.work_mode if decision else None,
        seniority=decision.seniority if decision else None,
        role_summary=decision.role_summary if decision else None,
        extraction={"facts": asdict(facts)} if facts else None,
        search_score=search.score if search else base.get("search_score"),
        date_posted=(str(listing.date_posted or listing.effective_from or "") or None) if listing else base.get("date_posted"),
    )


def redecide(
    store: Store, job_ids: list[str] | None, *, tags, known: list[str], criteria, tags_digest: str, log: Log
) -> tuple[int, int]:
    """Re-apply the rules to stored results. Returns (re-decided, sent back to the queue)."""
    rows = store.results_with_status()
    if job_ids is not None:
        wanted = set(job_ids)
        rows = [row for row in rows if row["job_id"] in wanted]
    done = requeued = 0
    for row in rows:
        stored = row.get("extraction") or {}
        if not stored.get("facts"):
            continue
        facts = Facts.from_dict(stored["facts"])
        if row.get("eval_status") == EVAL_RULES_ONLY and len(
            missing_required(facts, tags, set(known))
        ) <= criteria.max_missing_required:
            # Rejected on the rules alone; now it needs the model's extraction.
            store.clear_results([row["job_id"]])
            requeued += 1
            continue
        decision = decide(facts, tags=tags, known=known, criteria=criteria)
        _save(
            store, None, row, job_id=row["job_id"], decision=decision, facts=facts, known=known,
            model=row.get("model"), tags_digest=tags_digest, eval_status=row.get("eval_status") or EVAL_OK,
            note=row.get("note"), search=None,
        )
        done += 1
    log(f"re-decided {done} stored result(s); {requeued} sent back for a model evaluation")
    return done, requeued


def run(
    cfg: Config,
    *,
    limit: int | None = None,
    redecide_all: bool = False,
    dry_run: bool = False,
    model: str | None = None,
    tech_extractor: str | None = None,
    text_only: bool = False,
    log: Log = print,
    chat_fn=chat,
) -> dict[str, Any]:
    started = time.monotonic()
    tags = load_tags(cfg.resume.tag_aliases)
    criteria = load_criteria(cfg)
    model_name = model or cfg.ollama.model

    base_url: str | None
    try:
        base_url = resolve_ollama_url(cfg)
    except Exception as exc:  # noqa: BLE001 - reported, the rules part still runs
        base_url = None
        log(f"Ollama is not reachable ({exc}); only rule-based decisions will be made")

    known = known_technologies(cfg, tags, base_url=base_url)
    digest = tags_hash(known)
    store = Store(cfg.storage.sqlite)
    summary: dict[str, Any] = {"started_at": utcnow(), "model": model_name, "tags_hash": digest}

    # Technologies for listings whose board gives no lists: the small tech
    # model when configured (and present), else the LLM's extraction.
    tech_model: TechModel | None = None
    if (tech_extractor or cfg.determinator.tech_extractor) == "logreg":
        try:
            tech_model = TechModel.load(cfg.determinator.tech_model)
            log(f"technologies without a board list: tech model {tech_model.name}")
        except TechModelError as exc:
            log(f"WARNING: {exc}; using the LLM's technology extraction instead")
    summary["tech_extractor"] = tech_model.name if tech_model else "llm"
    try:
        # Item 6: re-decide when the resume gained a technology.
        previous = store.meta_json("resume_tags")
        gained = sorted(set(known) - set(previous or [])) if previous is not None else []
        if redecide_all:
            summary["redecided"] = redecide(store, None, tags=tags, known=known, criteria=criteria, tags_digest=digest, log=log)
        elif gained:
            log("resume gained: " + ", ".join(gained))
            stale = store.stale_missing(gained)
            summary["redecided"] = redecide(store, stale, tags=tags, known=known, criteria=criteria, tags_digest=digest, log=log)
        store.meta_set("resume_tags", json.dumps(known))

        log("ranking current listings ...")
        with Source(cfg) as source:
            listings = {item.job_id: item for item in source.current()}
        ranked = rank(listings.values(), tags=tags, known=known, criteria=criteria, cfg=cfg)
        store.replace_search_index(item.as_row() for item in ranked)
        live = [item for item in ranked if item.excluded is None and item.dup_of is None]
        done_ids = store.evaluated_ids()
        todo = [item for item in live if item.features.job_id not in done_ids]
        if text_only:
            # Only listings whose board gives no technology lists (where the tech model applies).
            todo = [item for item in todo if item.features.techs_required is None]
        cap = limit if limit is not None else cfg.batch.max_per_run
        if cap is not None:
            todo = todo[:cap]
        summary.update(
            listings=len(ranked),
            excluded=sum(1 for item in ranked if item.excluded),
            duplicates=sum(1 for item in ranked if item.dup_of and not item.excluded),
            candidates=len(live),
            already_evaluated=len(live) - len([i for i in live if i.features.job_id not in done_ids]),
            todo=len(todo),
            todo_foreign=sum(1 for item in todo if item.foreign),
        )
        order = []
        if cfg.batch.foreign_first:
            order.append(f"{summary['todo_foreign']} foreign first")
        order.append("newest first" if cfg.batch.newest_first else "best band first")
        log(
            f"{summary['listings']} listings: {summary['excluded']} excluded, "
            f"{summary['duplicates']} duplicates, {summary['candidates']} candidates, "
            f"{summary['already_evaluated']} already evaluated, {len(todo)} to evaluate now "
            f"({', '.join(order)})"
        )
        if dry_run or not todo:
            return summary

        counts = {"yes": 0, "no": 0, "rules_only": 0, "failed": 0, "skipped": 0, "tech_model": 0}
        model_seconds: list[float] = []
        stopped = False
        try:
            for index, item in enumerate(todo, start=1):
                listing = listings[item.features.job_id]
                facts = facts_from_features(item.features)
                status, note, used_model = EVAL_OK, None, None
                if facts.required_board is None and tech_model is not None:
                    predicted = tech_model.predict(listing.title, listing.description or "")
                    facts.required_text, facts.nice_text = predicted.required, predicted.nice
                    facts.text_model = tech_model.name
                    counts["tech_model"] += 1
                has_tech_list = facts.required_board is not None or facts.required_text is not None

                # Rules first: the board's (or the tech model's) required list may already say no.
                if has_tech_list and len(
                    missing_required(facts, tags, set(known))
                ) > criteria.max_missing_required:
                    status = EVAL_RULES_ONLY
                    counts["rules_only"] += 1
                elif base_url is None:
                    log("  Ollama unavailable; stopping before the model step")
                    stopped = True
                    break
                else:
                    with_tech = not has_tech_list
                    prompt = extraction.build_prompt(listing, with_technologies=with_tech)
                    if not extraction.fits(prompt, num_ctx=cfg.ollama.num_ctx, num_predict=cfg.ollama.num_predict):
                        log(f"  skip (too long for num_ctx={cfg.ollama.num_ctx}): {listing.title[:60]}")
                        _save(store, listing, None, job_id=listing.job_id, decision=None, facts=None,
                              known=known, model=model_name, tags_digest=digest,
                              eval_status=EVAL_SKIPPED_TOO_LONG, note="description too long for the context window",
                              search=item)
                        counts["skipped"] += 1
                        continue
                    result = extraction.extract(
                        listing, base_url=base_url, model=model_name, num_ctx=cfg.ollama.num_ctx,
                        num_predict=cfg.ollama.num_predict, temperature=cfg.ollama.temperature,
                        timeout_s=cfg.ollama.timeout_s, with_technologies=with_tech, chat_fn=chat_fn,
                    )
                    used_model = model_name
                    if result.result is not None:
                        model_seconds.append(result.result.wall_s)
                    if not result.ok:
                        log(f"  extraction failed ({result.error}): {listing.title[:60]}")
                        _save(store, listing, None, job_id=listing.job_id, decision=None, facts=None,
                              known=known, model=model_name, tags_digest=digest, eval_status=EVAL_FAILED,
                              note=result.error, search=item)
                        counts["failed"] += 1
                        continue
                    facts.model = result.data
                    note = result.error

                decision = decide(facts, tags=tags, known=known, criteria=criteria)
                _save(store, listing, None, job_id=listing.job_id, decision=decision, facts=facts,
                      known=known, model=used_model, tags_digest=digest, eval_status=status, note=note,
                      search=item)
                counts[decision.worth_it] += 1
                eta = ""
                if model_seconds:
                    mean = sum(model_seconds) / len(model_seconds)
                    eta = f" eta~{(len(todo) - index) * mean / 3600:.1f}h"
                log(
                    f"  {index}/{len(todo)} [{item.band}{' foreign' if item.foreign else ''}] {decision.worth_it:>3} {decision.chance:>3} "
                    f"{'rules' if status == EVAL_RULES_ONLY else 'model'}{'+tm' if facts.required_text is not None else ''}{eta}  "
                    f"{listing.title[:60]} — {listing.company[:30]}"
                )
        except KeyboardInterrupt:
            stopped = True
            log("\nstopped; everything evaluated so far is saved")
        summary.update(counts=counts, stopped=stopped, model_seconds_mean=(
            round(sum(model_seconds) / len(model_seconds), 1) if model_seconds else None
        ))
        return summary
    finally:
        summary["finished_at"] = utcnow()
        summary["wall_s"] = round(time.monotonic() - started, 1)
        if not dry_run:
            store.meta_set("last_run", json.dumps(summary, default=str))
        store.close()
