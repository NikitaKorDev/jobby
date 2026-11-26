"""Pre-search: rank every current listing before the determinator sees it.

It ranks rather than filters. A listing is excluded only on strong evidence
(the board's own field plus a description that does not contradict it, or an
explicit title); anything unknown stays in. Every other listing gets a score
and a score band. The determinator works through foreign-board listings first
(batch.foreign_first), then by posting date, newest first, with the band
ordering listings of the same day (batch.newest_first; when off, band first
and newest within a band).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Iterable

from ..config import FOREIGN, Config, Criteria
from ..data.duck import Listing
from ..tags import Tags
from .normalize import (
    LEVEL_RANK,
    Vocabulary,
    build_vocabulary,
    canonical_techs,
    identity_key,
    levels_in,
    mentions_full_remote,
    min_years,
    similar,
    word_set,
    work_mode_from_text,
)

# Band thresholds on the score; bands are processed A, B, C, D.
BANDS = (("A", 5.0), ("B", 3.0), ("C", 1.0), ("D", float("-inf")))

# Words that look like technologies in a title but say nothing about the stack.
_GENERIC_TITLE_TERMS = {
    "it", "data", "web", "cloud", "security", "testing", "design", "analysis", "backend",
    "frontend", "mobile", "devops", "office", "word", "make", "less", "english", "rest",
    "api", "rest api", "d", "ai", "ml", "qa", "bi", "ux", "ui", "erp", "crm", "seo",
}


@dataclass
class Features:
    """Normalized facts about one listing (all lists use canonical names)."""

    job_id: str
    board: str | None
    title: str
    company: str
    date: str | None
    techs_required: list[str] | None
    techs_nice: list[str] | None
    techs_tags: list[str]
    techs_text: list[str]
    techs_title: list[str]
    levels: list[str]
    levels_source: str | None
    levels_conflict: bool
    years: int | None
    work_mode: str | None
    work_mode_source: str | None
    full_remote_mentioned: bool
    identity: str | None
    has_description: bool
    words: frozenset[str] = field(default_factory=frozenset, repr=False)

    @property
    def techs_all(self) -> list[str]:
        merged: dict[str, None] = {}
        for group in (self.techs_required or [], self.techs_nice or [], self.techs_tags):
            merged.update(dict.fromkeys(group))
        return list(merged) or list(self.techs_text)


@dataclass
class Ranked:
    features: Features
    score: float = 0.0
    band: str = "D"
    excluded: str | None = None
    dup_of: str | None = None
    signals: list[str] = field(default_factory=list)
    foreign: bool = False  # listed on a board outside search.polish_boards

    def as_row(self) -> dict:
        f = self.features
        return {
            "job_id": f.job_id,
            "board": f.board,
            "title": f.title,
            "company": f.company,
            "date": f.date,
            "score": round(self.score, 3),
            "band": self.band,
            "excluded": self.excluded,
            "dup_of": self.dup_of,
            "signals": self.signals,
            "features": {k: v for k, v in asdict(f).items() if k != "words"},
        }


def features_for(listing: Listing, tags: Tags, vocab: Vocabulary) -> Features:
    description = listing.description or ""
    required = (
        None if listing.technologies_required is None
        else canonical_techs(listing.technologies_required, tags)
    )
    nice = (
        None if listing.technologies_nice is None
        else canonical_techs(listing.technologies_nice, tags)
    )
    techs_tags = canonical_techs(listing.technologies, tags)
    techs_title = [
        name for name in vocab.find(listing.title, allow_ambiguous=True)
        if name not in _GENERIC_TITLE_TERMS
    ]
    techs_text = vocab.find(f"{listing.title}\n{description}")

    # Seniority: the board's normalized field, else its raw text, else the title.
    title_levels = levels_in(listing.title)
    if listing.seniority_levels:
        field_levels = [lvl for lvl in listing.seniority_levels if lvl in LEVEL_RANK]
    else:
        field_levels = levels_in(listing.seniority)
    if field_levels:
        levels, source = field_levels, "field"
    elif title_levels:
        levels, source = title_levels, "title"
    else:
        levels, source = [], None
    conflict = bool(field_levels and title_levels and not set(field_levels) & set(title_levels))

    # Work mode: the board's field, else the description.
    mode = (listing.work_mode or "").strip().lower() or None
    mode_source = "field" if mode else None
    if mode is None:
        mode = work_mode_from_text(description)
        mode_source = "description" if mode else None

    return Features(
        job_id=listing.job_id,
        board=listing.board,
        title=listing.title,
        company=listing.company,
        date=str(listing.date_posted or listing.effective_from or "") or None,
        techs_required=required,
        techs_nice=nice,
        techs_tags=techs_tags,
        techs_text=techs_text,
        techs_title=techs_title,
        levels=levels,
        levels_source=source,
        levels_conflict=conflict,
        years=min_years(description),
        work_mode=mode,
        work_mode_source=mode_source,
        full_remote_mentioned=mentions_full_remote(description),
        identity=identity_key(listing.company, listing.title),
        has_description=bool(description.strip()),
        words=word_set(description),
    )


def exclusion(f: Features, criteria: Criteria, cfg: Config) -> str | None:
    """A reason to skip the listing, only when the evidence is strong."""
    allowed_modes = set(criteria.work_modes_allowed)
    if (
        allowed_modes
        and f.work_mode_source == "field"
        and f.work_mode not in allowed_modes
        and not f.full_remote_mentioned
    ):
        return f"work mode is {f.work_mode} (board field, description agrees)"

    allowed_levels = set(criteria.seniority_allowed)
    if allowed_levels:
        title_levels = levels_in(f.title)
        title_ok = bool(set(title_levels) & allowed_levels)
        if title_levels and not title_ok:
            return f"title says {', '.join(title_levels)}"
        if f.levels_source == "field" and f.levels and not set(f.levels) & allowed_levels and not title_ok:
            return f"seniority is {', '.join(f.levels)} (board field)"

    if f.years is not None and f.years >= cfg.search.exclude_min_years:
        return f"asks for {f.years}+ years of experience"
    if not f.has_description:
        return "no description"
    return None


def score(f: Features, known: set[str]) -> tuple[float, list[str]]:
    """Higher means more likely to be a fit. Returns (score, human-readable signals)."""
    total = 0.0
    signals: list[str] = []

    techs = f.techs_all
    if techs:
        hit = [name for name in techs if name in known]
        coverage = len(hit) / len(techs)
        total += 3 * coverage
        source = "tags" if (f.techs_required or f.techs_nice or f.techs_tags) else "description"
        signals.append(f"{len(hit)}/{len(techs)} technologies known ({source})")

    if f.techs_required:
        missing = [name for name in f.techs_required if name not in known]
        covered = len(f.techs_required) - len(missing)
        total += 2 * covered / len(f.techs_required)
        total -= 0.75 * min(len(missing), 4)
        if missing:
            signals.append("missing required: " + ", ".join(missing[:6]))

    title_known = [name for name in f.techs_title if name in known]
    title_foreign = [name for name in f.techs_title if name not in known]
    if title_known:
        total += 2
        signals.append("title names " + ", ".join(title_known))
    elif title_foreign:
        total -= 2
        signals.append("title names " + ", ".join(title_foreign))

    text_known = [name for name in f.techs_text if name in known]
    total += 0.25 * min(len(text_known), 6)

    levels = set(f.levels)
    if levels & {"intern", "junior"}:
        total += 2
        signals.append("junior/intern")
    elif levels == {"mid"}:
        total += 0.5
    elif levels and min(LEVEL_RANK[lvl] for lvl in levels) >= LEVEL_RANK["senior"]:
        total -= 2

    if f.years is not None:
        if f.years <= 1:
            total += 0.5
        elif f.years >= 3:
            total -= 1
        signals.append(f"{f.years}+ years")

    if f.work_mode == "remote":
        total += 1
        signals.append(f"remote ({f.work_mode_source})")
    elif f.work_mode in {"hybrid", "office"}:
        total -= 1
        signals.append(f"{f.work_mode} ({f.work_mode_source})")
    return total, signals


def band_for(value: float) -> str:
    for name, threshold in BANDS:
        if value >= threshold:
            return name
    return BANDS[-1][0]


def _dup_preference(r: Ranked) -> tuple:
    f = r.features
    return (
        r.excluded is None,
        f.techs_required is not None,
        len(f.techs_all),
        f.has_description,
        f.date or "",
    )


def rank(
    listings: Iterable[Listing],
    *,
    tags: Tags,
    known: Iterable[str],
    criteria: Criteria,
    cfg: Config,
    extra_vocabulary: Iterable[str] = (),
) -> list[Ranked]:
    """Normalize, exclude, de-duplicate and score every listing."""
    items = list(listings)
    known_set = {tags.canonical(name) for name in known} - {None}
    vocab = build_vocabulary(
        (item.technologies for item in items),
        tags,
        min_listings=cfg.search.vocabulary_min_listings,
        extra=list(extra_vocabulary) + sorted(known_set),
    )
    ranked: list[Ranked] = []
    for listing in items:
        f = features_for(listing, tags, vocab)
        value, signals = score(f, known_set)
        ranked.append(
            Ranked(
                features=f,
                score=value,
                band=band_for(value),
                excluded=exclusion(f, criteria, cfg),
                signals=signals,
                foreign=cfg.search.origin(f.board) == FOREIGN,
            )
        )

    groups: dict[str, list[Ranked]] = {}
    for item in ranked:
        if item.features.identity:
            groups.setdefault(item.features.identity, []).append(item)
    for members in groups.values():
        if len(members) < 2:
            continue
        # Same company + title is only a duplicate when the descriptions match
        # too (one company can post several different jobs with one title).
        kept: list[Ranked] = []
        for item in sorted(members, key=_dup_preference, reverse=True):
            twin = next((k for k in kept if similar(k.features.words, item.features.words)), None)
            if twin is None:
                kept.append(item)
            else:
                item.dup_of = twin.features.job_id

    ranked.sort(
        key=lambda item: order_key(
            item, foreign_first=cfg.batch.foreign_first, newest_first=cfg.batch.newest_first
        )
    )
    return ranked


def order_key(item: Ranked, *, foreign_first: bool = True, newest_first: bool = True) -> tuple:
    """Processing order: foreign boards first, then newest day first, then band.

    With ``newest_first`` off the band comes before the date. Listings without
    a date go last within their group.
    """
    band_index = [name for name, _ in BANDS].index(item.band)
    day = (item.features.date or "")[:10]
    recency = (not day, _neg(day))
    origin = 0 if item.foreign or not foreign_first else 1
    if newest_first:
        return (origin, *recency, band_index, -item.score, item.features.job_id)
    return (origin, band_index, *recency, -item.score, item.features.job_id)


def _neg(text: str) -> str:
    # Sort ISO dates descending inside an ascending tuple sort.
    return "".join(chr(0x10FFFF - ord(ch)) for ch in text)
