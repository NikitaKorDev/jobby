"""Rule-based decision.

The model only extracts facts (see extract.py). Everything here is plain
Python over those facts, the board's own fields and config/criteria.yaml, so
every "no" names the rule that caused it and a stored result can be
re-decided without the model when the resume tags or the criteria change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from ..config import SENIORITY_LEVELS, Criteria
from ..search.normalize import canonical_techs, is_non_tech, levels_in
from ..tags import Tags

LANGUAGE_NAMES = {
    "angielski": "english", "polski": "polish", "niemiecki": "german", "deutsch": "german",
    "francuski": "french", "hiszpański": "spanish", "włoski": "italian", "rosyjski": "russian",
    "ukraiński": "ukrainian", "czeski": "czech", "niderlandzki": "dutch", "holenderski": "dutch",
}


@dataclass
class Facts:
    """Everything the decision needs about one listing (stored for re-decides)."""

    title: str = ""
    # From the board (normalized), None when the board does not provide them.
    required_board: list[str] | None = None
    nice_board: list[str] | None = None
    techs_all: list[str] = field(default_factory=list)
    techs_title: list[str] = field(default_factory=list)
    levels: list[str] = field(default_factory=list)
    levels_source: str | None = None
    work_mode: str | None = None
    work_mode_source: str | None = None
    years_text: int | None = None
    # From the small tech model (tech_model.py) when the board gives no lists;
    # None when it was not used. Ranks below the board's lists, above the LLM's.
    required_text: list[str] | None = None
    nice_text: list[str] | None = None
    text_model: str | None = None
    # From the model; None when the model was not asked.
    model: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Facts":
        known = {name for name in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in data.items() if key in known})


@dataclass
class Decision:
    worth_it: str
    chance: int
    missing_required: list[str]
    reasoning: str
    reasons_no: list[str]
    role_summary: str | None
    work_mode: str | None
    seniority: str | None


def _language(name: Any) -> str:
    text = str(name or "").strip().lower()
    return LANGUAGE_NAMES.get(text, text)


def required_technologies(facts: Facts, tags: Tags) -> tuple[list[str], str]:
    """(canonical required technologies, where they came from)."""
    if facts.required_board is not None:
        return list(facts.required_board), "board"
    if facts.required_text is not None:
        return list(facts.required_text), "tech model"
    model = facts.model or {}
    raw = model.get("required_technologies")
    if isinstance(raw, list):
        return canonical_techs([str(item) for item in raw], tags), "description"
    return [], "unknown"


def nice_technologies(facts: Facts, tags: Tags) -> list[str]:
    if facts.nice_board is not None:
        return list(facts.nice_board)
    if facts.nice_text is not None:
        return list(facts.nice_text)
    raw = (facts.model or {}).get("nice_to_have_technologies")
    return canonical_techs([str(item) for item in raw], tags) if isinstance(raw, list) else []


def effective_work_mode(facts: Facts) -> tuple[str | None, str | None]:
    """The board's field wins; then the model's reading; then the description regexes."""
    if facts.work_mode and facts.work_mode_source == "field":
        return facts.work_mode, "board"
    model_mode = str((facts.model or {}).get("work_mode") or "").strip().lower()
    if model_mode in {"remote", "hybrid", "office"}:
        return model_mode, "description"
    if facts.work_mode:
        return facts.work_mode, "description"
    return None, None


def effective_levels(facts: Facts) -> list[str]:
    if facts.levels:
        return list(facts.levels)
    model_level = str((facts.model or {}).get("seniority") or "").strip().lower()
    return levels_in(model_level) if model_level and model_level != "unknown" else []


def effective_years(facts: Facts) -> int | None:
    value = (facts.model or {}).get("min_years_experience")
    try:
        years = int(value) if value is not None else None
    except (TypeError, ValueError):
        years = None
    if years is not None and 0 <= years <= 20:
        return years
    return facts.years_text


def required_languages(facts: Facts) -> list[str]:
    out: list[str] = []
    for item in (facts.model or {}).get("required_languages") or []:
        name = _language(item.get("language") if isinstance(item, dict) else item)
        if name and name not in out:
            out.append(name)
    return out


def missing_required(facts: Facts, tags: Tags, known: set[str]) -> list[str]:
    required, _ = required_technologies(facts, tags)
    return [name for name in required if name not in known and not is_non_tech(name)]


def decide(facts: Facts, *, tags: Tags, known: Iterable[str], criteria: Criteria) -> Decision:
    known_set = {name for name in (tags.canonical(item) for item in known) if name}
    reasons_no: list[str] = []
    notes: list[str] = []

    required, required_source = required_technologies(facts, tags)
    missing = [name for name in required if name not in known_set and not is_non_tech(name)]
    if len(missing) > criteria.max_missing_required:
        reasons_no.append("missing required: " + ", ".join(missing))

    mode, mode_source = effective_work_mode(facts)
    if criteria.work_modes_allowed and mode and mode not in criteria.work_modes_allowed:
        reasons_no.append(f"{mode} ({mode_source})")

    languages = required_languages(facts)
    if criteria.languages_allowed:
        other = [name for name in languages if name not in criteria.languages_allowed]
        if other:
            reasons_no.append("requires " + ", ".join(other))

    years = effective_years(facts)
    if criteria.max_years_experience is not None and years is not None and years > criteria.max_years_experience:
        reasons_no.append(f"asks for {years}+ years")

    levels = effective_levels(facts)
    if criteria.seniority_allowed and levels and not set(levels) & set(criteria.seniority_allowed):
        reasons_no.append("seniority " + ", ".join(levels))

    # chance: a ranking score only, never a probability.
    chance = 50.0
    if required:
        covered = len(required) - len(missing)
        chance += 25 * covered / len(required) - 10 * len(missing)
        notes.append(f"knows {covered}/{len(required)} required ({required_source})")
    else:
        techs = facts.techs_all
        if techs:
            hit = sum(1 for name in techs if name in known_set)
            chance += 15 * hit / len(techs)
            notes.append(f"knows {hit}/{len(techs)} listed technologies")
        else:
            notes.append("no technology list")
    nice = nice_technologies(facts, tags)
    if nice:
        chance += 10 * sum(1 for name in nice if name in known_set) / len(nice)
    if levels:
        best = min(SENIORITY_LEVELS.index(level) for level in levels)
        chance += {0: 12, 1: 10, 2: 0}.get(best, -10)
    else:
        chance -= 5
    if years is not None:
        chance += 5 if years <= 1 else (0 if years <= 2 else -10)
    if mode == "remote":
        chance += 5
    elif mode is None:
        chance -= 5
        notes.append("work mode unknown")
    if any(name in known_set for name in facts.techs_title):
        chance += 5
    chance_int = int(max(0, min(100, round(chance))))

    if levels:
        notes.append("/".join(levels))
    if mode:
        notes.append(mode)
    if years:
        notes.append(f"{years}+ years")

    worth_it = "no" if reasons_no else "yes"
    head = ("Not worth it: " + "; ".join(reasons_no) + ".") if reasons_no else "Fits the criteria."
    detail = "; ".join(notes)
    reasoning = f"{head} {detail[:1].upper()}{detail[1:]}." if detail else head
    summary = str((facts.model or {}).get("role_summary") or "").strip() or None
    return Decision(
        worth_it=worth_it,
        chance=chance_int,
        missing_required=missing,
        reasoning=reasoning,
        reasons_no=reasons_no,
        role_summary=summary,
        work_mode=mode,
        seniority=", ".join(levels) or None,
    )
