"""(listing, technology) candidates: one row per technology a description mentions.

Every model labels candidates as required / nice / other. A technology the
description never mentions can't be predicted by any text-only method, which
is why the "found in text" ceiling is reported next to every score.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Iterable, Iterator

from .common import cue_spans, lower_keep_length, mention_context

_WORD = re.compile(r"[a-ząćęłńóśźż][a-ząćęłńóśźż+#.\-]{1,}")


def candidates(listing: dict) -> list[dict]:
    text = listing["description"]
    low = lower_keep_length(text)
    cues = cue_spans(low)
    title = (listing.get("title") or "").lower()
    by: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for name, start, end in listing["mentions"]:
        by[name].append((start, end))
    req, nice = set(listing.get("required") or []), set(listing.get("nice") or [])
    order = sorted(by, key=lambda name: by[name][0][0])
    out = []
    for rank, name in enumerate(order):
        spans = by[name]
        ctxs = [mention_context(text, low, cues, s, e) for s, e in spans]
        surfaces = {text[s:e].lower() for s, e in spans}
        out.append({
            "job_id": listing["job_id"],
            "tech": name,
            "label": "required" if name in req else ("nice" if name in nice else "other"),
            "title": listing.get("title") or "",
            "n": len(spans),
            "first_pos": spans[0][0] / max(1, len(text)),
            "rank_frac": rank / max(1, len(order)),
            "n_techs": len(order),
            "in_title": name in title or any(s in title for s in surfaces),
            "kinds": Counter(c["section_kind"] for c in ctxs),
            "first_kind": ctxs[0]["section_kind"],
            "section_words": sorted({c["section_word"] for c in ctxs if c["section_word"]}),
            "inline_nice": any(c["inline_nice"] for c in ctxs),
            "sentences": [c["sentence"] for c in ctxs[:4]],
            "contexts": [(c["left"][-160:], c["mention"], c["right"][:60]) for c in ctxs[:3]],
        })
    return out


def iter_candidates(listings: Iterable[dict]) -> Iterator[dict]:
    for listing in listings:
        yield from candidates(listing)


def lr_features(c: dict) -> dict[str, float]:
    """Hand-made features for the linear model (no board identity: the target
    boards are different ones)."""
    f: dict[str, float] = {
        "log_n": math.log1p(c["n"]),
        "first_pos": c["first_pos"],
        "rank_frac": c["rank_frac"],
        "log_n_techs": math.log1p(c["n_techs"]),
        "in_title": float(c["in_title"]),
        "inline_nice": float(c["inline_nice"]),
        f"first_kind={c['first_kind']}": 1.0,
        f"tech={c['tech']}": 1.0,
    }
    total = sum(c["kinds"].values()) or 1
    for kind, count in c["kinds"].items():
        f[f"kind={kind}"] = count / total
    for word in c["section_words"]:
        f[f"sec={word}"] = 1.0
    words = set()
    for sentence in c["sentences"]:
        words.update(_WORD.findall(sentence))
    for word in words:
        f[f"w={word}"] = 1.0
    return f


def encoder_text(c: dict) -> tuple[str, str]:
    """(segment A, segment B) for the transformer: the candidate and its contexts."""
    a = (
        f"{c['tech']} | {c['title']} | x{min(c['n'], 9)} | {c['first_kind']}"
        f"{' | title' if c['in_title'] else ''}{' | plus' if c['inline_nice'] else ''}"
    )
    b = " … ".join(f"{left} [[{mention}]] {right}" for left, mention, right in c["contexts"])
    return a, b
