"""(listing, technology) candidates: one row per technology a description mentions.

Every model labels candidates as required / nice / other. A technology the
description never mentions can't be predicted by any text-only method, which
is why the "found in text" ceiling is reported next to every score.
"""

from __future__ import annotations

from typing import Iterable, Iterator

# The feature code lives in jobby (the determinator uses it); one implementation.
from jobby.determinator.tech_model import candidates, lr_features  # noqa: F401


def iter_candidates(listings: Iterable[dict]) -> Iterator[dict]:
    for listing in listings:
        yield from candidates(listing)


def encoder_text(c: dict) -> tuple[str, str]:
    """(segment A, segment B) for the transformer: the candidate and its contexts."""
    a = (
        f"{c['tech']} | {c['title']} | x{min(c['n'], 9)} | {c['first_kind']}"
        f"{' | title' if c['in_title'] else ''}{' | plus' if c['inline_nice'] else ''}"
    )
    b = " … ".join(f"{left} [[{mention}]] {right}" for left, mention, right in c["contexts"])
    return a, b
