"""Shared pieces of the tiny-extractor experiment.

Task: given a job description, which technologies does it REQUIRE and which
are only NICE to have? Today qwen3.5:2b answers that (~15 s per listing on the
CPU). The experiment checks whether a much smaller model trained on our own
data can answer it instead.

Framing: technology mentions are found deterministically (the same vocabulary
idea as jobby/search), and the model only labels each mention in its context:
required / nice / other. Labels come for free from justjoin and nofluff, whose
boards list required and nice-to-have technologies separately from the
free-text description (distant supervision).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable, Iterator

from jobby.determinator.tech_model import (  # noqa: F401 - re-exported for the experiment scripts
    SKIP_IN_TEXT,
    Finder,
    cue_spans,
    lower_keep_length,
    mention_context,
)
from jobby.search.normalize import canonical_techs, identity_key
from jobby.tags import Tags, load_tags

ROOT = Path(__file__).resolve().parents[2]  # jobby/
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
DUCKDB = ROOT.parent / "job_listings.duckdb"
LABELS = ("required", "nice", "other")

# -- io -------------------------------------------------------------------------
def company_bucket(company: str | None) -> int:
    key = (identity_key(company, "x") or (company or "").lower()).split("|")[0]
    return int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16) % 100


def split_for(company: str | None) -> str:
    bucket = company_bucket(company)
    return "train" if bucket < 80 else ("dev" if bucket < 90 else "test")


def write_jsonl(path: Path, rows: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_jsonl(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def canon(raw: Iterable[str] | None, t: Tags) -> list[str]:
    return canonical_techs(list(raw or []), t)


def mention_rows(listing: dict) -> list[dict]:
    """Per-mention examples of one listing (label from the board lists)."""
    text = listing["description"]
    low = lower_keep_length(text)
    cues = cue_spans(low)
    req, nice = set(listing.get("required") or []), set(listing.get("nice") or [])
    rows = []
    for name, start, end in listing["mentions"]:
        ctx = mention_context(text, low, cues, start, end)
        label = "required" if name in req else ("nice" if name in nice else "other")
        rows.append({"job_id": listing["job_id"], "tech": name, "label": label, **ctx})
    return rows
