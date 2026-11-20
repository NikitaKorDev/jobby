"""Tailor a copy of the source resume to one listing.

Flow: copy the source DOCX -> describe its body paragraphs -> ask the model for
a JSON plan of edits addressed by paragraph index -> drop every edit the guard
rejects -> apply the rest to the copy, preserving formatting -> save.

The source resume is only ever read. If every proposed edit is dropped the
result is an unchanged copy; a reply that is not a usable JSON plan is an
error (the queue entry fails and can be retried).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from docx import Document

from ..config import Config
from ..ollama_client import chat, parse_json_object
from ..resume import resume_text
from ..tags import Tags, load_tags
from .docx_edit import ParaInfo, bullet_blocks, describe, reorder_block, rewrite_paragraph
from .guard import Guard
from .naming import resume_file_name

log = logging.getLogger("jobby.tailor")

PROMPT_VERSION = "tailor-v2"
# Rewrites need more output than the determinator's num_predict (320).
# Defaults only; the live values come from the `tailor:` section of jobby.yaml.
TAILOR_NUM_PREDICT = 1400
MAX_REWRITES = 6
MIN_REWRITES = 3
# Conservative chars-per-token estimate for mixed Polish/English text.
CHARS_PER_TOKEN = 3.0
PROMPT_MARGIN_TOKENS = 200
MIN_DESCRIPTION_CHARS = 600

ChatFn = Callable[..., Any]


class TailorError(RuntimeError):
    """Tailoring could not produce a resume."""


@dataclass
class TailorResult:
    path: Path
    proposed: int = 0
    kept: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    model_s: float = 0.0
    total_s: float = 0.0
    description_chars: int = 0
    description_truncated: bool = False


SYSTEM_TEMPLATE = """You tailor a resume to one job listing with small, honest edits.
The resume is given as numbered paragraphs. Paragraphs marked [fixed] must not be changed.
Bullets that share a block id (B<number>) form one list.

Your job:
1. Rewrite {min_rewrites} to {max_rewrites} editable paragraphs that matter most for this job (the summary and the most relevant experience bullets). Each rewrite must visibly differ from the original: lead with what the job asks for, use the job's wording for things the resume already contains, and move the relevant part of the sentence to the front.
2. Reorder the bullets of the blocks where a different order puts the job-relevant bullets first.

Example: original "Wrote Python scripts that automated monthly reports for the finance team." for a job about data pipelines -> "Automated monthly finance reporting with Python scripts, building a repeatable data pipeline."

Forbidden (such edits are discarded automatically):
- adding any technology, tool, skill, employer, certification, achievement, number or date that the resume does not already contain;
- changing names, numbers, dates or job titles;
- editing [fixed] paragraphs.

Keep each rewrite close to the original length and in the resume's language (not the listing's).
Reply with JSON only, in this shape:
{{"rewrites": [{{"index": <paragraph number>, "text": "<full new paragraph text>"}}], "reorders": [{{"order": [<every paragraph number of one block, in the new order>]}}]}}

RESUME:
{paragraphs}"""

USER_TEMPLATE = """JOB LISTING
Title: {title}
Company: {company}
Technologies: {technologies}
Description:
{description}"""


def _render_paragraphs(infos: Sequence[ParaInfo]) -> str:
    lines = []
    for info in infos:
        if info.kind == "empty":
            continue
        tags = []
        if info.block is not None:
            tags.append(f"B{info.block}")
        if not info.editable:
            tags.append("fixed")
        label = f"[{info.index}]" + (f" ({', '.join(tags)})" if tags else "")
        lines.append(f"{label} {info.text}")
    return "\n".join(lines)


def _estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def _fit_description(description: str, budget_tokens: int) -> tuple[str, bool]:
    text = "\n".join(line.strip() for line in description.splitlines())
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    text = text.strip()
    max_chars = max(MIN_DESCRIPTION_CHARS, int(budget_tokens * CHARS_PER_TOKEN))
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    space = cut.rfind(" ")
    if space > max_chars * 0.8:
        cut = cut[:space]
    return cut.rstrip() + " [...truncated]", True


def build_prompt(
    cfg: Config,
    infos: Sequence[ParaInfo],
    *,
    title: str,
    company: str,
    technologies: Sequence[str],
    description: str,
    num_predict: int | None = None,
) -> tuple[str, str, bool]:
    """(system, user, description_truncated), sized for cfg.ollama.num_ctx."""
    if num_predict is None:
        num_predict = cfg.tailor.num_predict
    system = SYSTEM_TEMPLATE.format(
        min_rewrites=cfg.tailor.min_rewrites,
        max_rewrites=cfg.tailor.max_rewrites,
        paragraphs=_render_paragraphs(infos),
    )
    header = USER_TEMPLATE.format(
        title=title or "-",
        company=company or "-",
        technologies=", ".join(technologies) or "-",
        description="",
    )
    used = _estimate_tokens(system) + _estimate_tokens(header) + PROMPT_MARGIN_TOKENS
    budget = cfg.ollama.num_ctx - num_predict - used
    fitted, truncated = _fit_description(description or "", budget)
    if truncated:
        log.warning("description truncated to %d chars to fit num_ctx=%d", len(fitted), cfg.ollama.num_ctx)
    user = header + fitted
    total = _estimate_tokens(system) + _estimate_tokens(user) + num_predict
    if total > cfg.ollama.num_ctx:
        log.warning(
            "tailoring prompt may exceed num_ctx (%d estimated tokens incl. output > %d)",
            total,
            cfg.ollama.num_ctx,
        )
    return system, user, truncated


def _as_int(value: Any) -> int | None:
    try:
        number = int(str(value).strip().lstrip("[").rstrip("]"))
    except (TypeError, ValueError):
        return None
    return number


def parse_plan(text: str) -> tuple[list[dict[str, Any]], list[list[int]]]:
    """Return (rewrites, reorders) from the model's JSON reply."""
    data, error = parse_json_object(text)
    if data is None:
        raise TailorError(f"model reply is not a JSON plan: {error}")
    raw_rewrites = data.get("rewrites") or data.get("edits") or []
    raw_reorders = data.get("reorders") or data.get("reorder") or []
    if not isinstance(raw_rewrites, list) or not isinstance(raw_reorders, list):
        raise TailorError("model reply has no rewrites/reorders lists")
    rewrites = []
    for item in raw_rewrites:
        if not isinstance(item, dict):
            continue
        index = _as_int(item.get("index", item.get("paragraph")))
        new_text = item.get("text", item.get("new_text"))
        rewrites.append({"index": index, "text": new_text if isinstance(new_text, str) else None})
    reorders = []
    for item in raw_reorders:
        order = item.get("order") if isinstance(item, dict) else item
        if isinstance(order, list):
            reorders.append([_as_int(value) for value in order])
    return rewrites, reorders


def _call_model(chat_fn: ChatFn, cfg: Config, base_url: str, system: str, user: str) -> str:
    reply = chat_fn(
        base_url,
        cfg.tailor.model or cfg.ollama.model,
        system=system,
        prompt=user,
        num_ctx=cfg.ollama.num_ctx,
        num_predict=cfg.tailor.num_predict,
        temperature=cfg.ollama.temperature,
        timeout_s=cfg.ollama.timeout_s,
        think=False,
        json_mode=True,
    )
    return reply if isinstance(reply, str) else str(getattr(reply, "text", reply))


def apply_plan(
    doc,
    infos: Sequence[ParaInfo],
    guard: Guard,
    rewrites: Sequence[dict[str, Any]],
    reorders: Sequence[Sequence[int | None]],
    *,
    max_rewrites: int = MAX_REWRITES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and apply edits to ``doc``. Returns (kept, dropped)."""
    paragraphs = list(doc.paragraphs)  # proxies stay valid after reordering
    by_index = {info.index: info for info in infos}
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []

    def drop(edit: dict[str, Any], reason: str) -> None:
        edit = {**edit, "reason": reason}
        dropped.append(edit)
        log.info("dropped %s edit %s: %s", edit["type"], edit.get("index", edit.get("order")), reason)

    seen: set[int] = set()
    for item in rewrites:
        index, new_text = item.get("index"), item.get("text")
        info = by_index.get(index) if index is not None else None
        edit = {"type": "rewrite", "index": index, "old": info.text if info else None, "new": new_text}
        if info is None:
            drop(edit, "unknown paragraph index")
            continue
        if new_text is None or not new_text.strip():
            drop(edit, "empty text")
            continue
        if index in seen:
            drop(edit, "duplicate edit of the same paragraph")
            continue
        if len(kept) >= max_rewrites:  # kept holds only rewrites at this point
            drop(edit, f"more than {max_rewrites} rewrites")
            continue
        if not info.editable:
            drop(edit, f"paragraph is fixed ({info.kind})")
            continue
        reason = guard.check_rewrite(info.text, new_text)
        if reason is None:
            reason = rewrite_paragraph(paragraphs[index], new_text)
        if reason is not None:
            drop(edit, reason)
            continue
        seen.add(index)
        edit["new"] = " ".join(new_text.split())
        kept.append(edit)

    blocks = bullet_blocks(infos)
    block_of = {index: block for block, members in blocks.items() for index in members}
    reordered: set[int] = set()
    for order in reorders:
        if any(value is None for value in order) or not order:
            drop({"type": "reorder", "order": list(order)}, "order is not a list of paragraph numbers")
            continue
        # Models often list a whole section (heading, job line, bullets). Only the
        # bullets move: take each block's members in the order the model gave.
        touched = list(dict.fromkeys(block_of[index] for index in order if index in block_of))
        if not touched:
            drop({"type": "reorder", "order": list(order)}, "paragraphs are not a bullet block")
            continue
        for block in touched:
            members = blocks[block]
            sub = [index for index in order if block_of.get(index) == block]
            edit = {"type": "reorder", "order": sub, "block": block}
            if sorted(sub) != sorted(members):
                drop(edit, f"order must contain each paragraph of block B{block} exactly once {members}")
                continue
            if block in reordered:
                drop(edit, "block already reordered")
                continue
            if sub == members:
                drop(edit, "no change")
                continue
            reorder_block(paragraphs, members, sub)
            reordered.add(block)
            kept.append(edit)
    return kept, dropped


def tailor_resume(
    cfg: Config,
    *,
    job_id: str,
    company: str | None,
    title: str | None,
    description: str,
    technologies: Sequence[str] = (),
    out_dir: str | Path | None = None,
    chat_fn: ChatFn = chat,
    base_url: str | None = None,
    tags: Tags | None = None,
) -> TailorResult:
    started = time.perf_counter()
    source = Path(cfg.resume.source_path)
    if not source.is_file():
        raise TailorError(f"source resume not found: {source}")
    target_dir = Path(out_dir) if out_dir is not None else Path(cfg.paths.resumes_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / resume_file_name(company, title, job_id)
    if target.resolve() == source.resolve():
        raise TailorError("refusing to overwrite the source resume")

    if tags is None:
        try:
            tags = load_tags(cfg.resume.tag_aliases)
        except Exception as exc:  # the guard still works on capitalization/symbols
            log.warning("tag vocabulary unavailable, guard uses capitalization only: %s", exc)
    guard = Guard(resume_text(source), tags=tags, extra_terms=technologies)

    partial = target.with_name(f".{target.stem}.partial.docx")
    shutil.copyfile(source, partial)
    try:
        doc = Document(str(partial))
        infos = describe(doc)
        system, user, truncated = build_prompt(
            cfg,
            infos,
            title=title or "",
            company=company or "",
            technologies=technologies,
            description=description,
        )
        if base_url is None:
            from ..config import resolve_ollama_url

            base_url = resolve_ollama_url(cfg)
        model_started = time.perf_counter()
        reply = _call_model(chat_fn, cfg, base_url, system, user)
        model_s = time.perf_counter() - model_started
        log.debug("%s: model reply: %s", job_id, reply)
        rewrites, reorders = parse_plan(reply)
        kept, dropped = apply_plan(doc, infos, guard, rewrites, reorders, max_rewrites=cfg.tailor.max_rewrites)
        if not kept:
            log.warning("%s: every proposed edit was dropped; saving an unchanged copy", job_id)
        doc.save(str(partial))
        os.replace(partial, target)
    finally:
        if partial.exists():
            partial.unlink()

    result = TailorResult(
        path=target,
        proposed=len(rewrites) + len(reorders),
        kept=kept,
        dropped=dropped,
        model_s=model_s,
        total_s=time.perf_counter() - started,
        description_chars=len(description or ""),
        description_truncated=truncated,
    )
    log.info(
        "%s: tailored resume %s (proposed %d, kept %d, dropped %d, model %.1fs)",
        job_id,
        target.name,
        result.proposed,
        len(kept),
        len(dropped),
        model_s,
    )
    return result


# -- listing context -------------------------------------------------------

def _extraction_terms(extraction: Any) -> list[str]:
    if not isinstance(extraction, dict):
        return []
    terms: list[str] = []
    for key in ("required_technologies", "nice_to_have_technologies"):
        values = extraction.get(key) or []
        if isinstance(values, list):
            terms.extend(str(value) for value in values if str(value).strip())
    return terms


def fallback_description(stored: dict[str, Any] | None) -> str:
    """A short description built from Jobby's stored result when DuckDB is unavailable."""
    if not stored:
        return ""
    lines = []
    if stored.get("role_summary"):
        lines.append(f"Role summary: {stored['role_summary']}")
    extraction = stored.get("extraction")
    terms = _extraction_terms(extraction)
    if isinstance(extraction, dict):
        required = extraction.get("required_technologies") or []
        nice = extraction.get("nice_to_have_technologies") or []
        if required:
            lines.append("Required: " + ", ".join(map(str, required)))
        if nice:
            lines.append("Nice to have: " + ", ".join(map(str, nice)))
        if extraction.get("seniority") and extraction.get("seniority") != "unknown":
            lines.append(f"Seniority: {extraction['seniority']}")
    elif terms:
        lines.append("Technologies: " + ", ".join(terms))
    for key, label in (("seniority", "Seniority"), ("work_mode", "Work mode"), ("city", "City")):
        if stored.get(key) and not any(line.startswith(label) for line in lines):
            lines.append(f"{label}: {stored[key]}")
    return "\n".join(lines)


def listing_context(cfg: Config, job_id: str, stored: dict[str, Any] | None) -> tuple[str, list[str], str]:
    """(description, technologies, source label) for one listing.

    Reads the source DuckDB read-only; falls back to the stored result.
    """
    technologies = _extraction_terms((stored or {}).get("extraction"))
    try:
        from ..data.duck import Source

        with Source(cfg) as source:
            listing = source.get(job_id)
        if listing is not None and listing.description.strip():
            merged = list(dict.fromkeys([*listing.technologies, *technologies]))
            return listing.description, merged, "duckdb"
        log.warning("%s: no description in the source database; using stored fields", job_id)
    except Exception as exc:  # locked/rebuilding DB, missing file, schema change
        log.warning("%s: source database unavailable (%s); using stored fields", job_id, exc)
    return fallback_description(stored), technologies, "stored"


def summary(result: TailorResult) -> str:
    return json.dumps(
        {
            "file": result.path.name,
            "proposed": result.proposed,
            "kept": len(result.kept),
            "dropped": len(result.dropped),
            "model_s": round(result.model_s, 1),
        }
    )
