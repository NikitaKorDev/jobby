"""File names for tailored resumes.

``"{company} - {title} - {id}.docx"`` with characters that Windows, macOS or
Linux reject removed, whitespace collapsed and the whole name kept short.

Jobby's job_ids are ``"<board>:<listing URL>"`` (59-189 characters), which
would make unreadable, over-long file names. A short job_id (<= 32 chars after
cleaning) is used verbatim; a longer one becomes ``"<board>-<sha1[:10]>"``,
which is stable and unique per job_id. The database maps job_id -> file path,
so the name only needs to be unique and recognizable.
"""

from __future__ import annotations

import hashlib
import re

MAX_NAME_CHARS = 120
MAX_ID_CHARS = 32
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def clean_part(text: str | None) -> str:
    cleaned = _ILLEGAL_RE.sub(" ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.strip(" .")


def short_id(job_id: str) -> str:
    cleaned = clean_part(job_id).replace(" ", "")
    if cleaned and len(cleaned) <= MAX_ID_CHARS:
        return cleaned
    board = clean_part(str(job_id).split(":", 1)[0]).replace(" ", "")[:16] if ":" in str(job_id) else ""
    digest = hashlib.sha1(str(job_id).encode("utf-8")).hexdigest()[:10]
    return f"{board}-{digest}" if board else digest


def resume_file_name(company: str | None, title: str | None, job_id: str) -> str:
    ident = short_id(job_id)
    suffix = f" - {ident}.docx"
    head = " - ".join(part for part in (clean_part(company), clean_part(title)) if part)
    budget = MAX_NAME_CHARS - len(suffix)
    if len(head) > budget:
        head = head[:budget].rstrip(" .-")
    return f"{head}{suffix}" if head else f"{ident}.docx"
