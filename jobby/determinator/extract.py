"""Model extraction: facts from one job description, nothing else.

The model never sees the resume and never judges fit. It reads the listing
and reports what the listing asks for; decide.py applies the rules. Small
local models are far more reliable at this than at applying rules themselves
(in the 2026-11-15 benchmark, every listing came back "no", with spoken
languages and duties counted as missing technologies).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..config import SENIORITY_LEVELS
from ..data.duck import Listing
from ..ollama_client import ChatResult, OllamaError, chat, parse_json_object

# v2: JSON-schema constrained output, 12-word role summary.
PROMPT_VERSION = "extract-v2"

# Rough characters per token for budget checks (Polish text tokenizes worse).
CHARS_PER_TOKEN = 3.0

SYSTEM = (
    "You extract facts from job listings. You report only what the listing states, "
    "answer strictly in JSON, and never guess."
)

_RULES = """\
RULES
- The listing may be in Polish or English. Answer in English.
- work_mode: "remote" only if the job can be done fully remotely; "hybrid" if some
  office days are required; "office" if on-site; "unknown" if the listing does not say.
  Polish hints: "praca zdalna" = remote, "hybrydowa" = hybrid, "stacjonarna" = office.
- min_years_experience: the smallest number of years of experience the listing
  requires, as an integer; null if it states none.
- required_languages: spoken languages the listing REQUIRES, with the level if
  stated (e.g. {{"language": "english", "level": "B2"}}). Lower-case English names.
  Do not include programming languages. [] if none.
- seniority: one of intern, junior, mid, senior, lead, expert, manager, or "unknown".
- role_summary: one short sentence on what the job is (max 12 words).{tech_rules}
- Reply with the JSON object only."""

_TECH_RULES = """
- required_technologies: technologies, tools and frameworks the listing REQUIRES
  (sections like "Requirements", "Must have", "Wymagania", "Oczekujemy",
  "Czego oczekujemy"). Short names (e.g. "Python", "PostgreSQL"). Do not include
  spoken languages, soft skills, duties, degrees or years.
- nice_to_have_technologies: technologies listed as a plus ("Nice to have",
  "Mile widziane", "Dodatkowym atutem"). [] if none."""

_FORMAT = """\
{{"work_mode": "remote" | "hybrid" | "office" | "unknown",
  "min_years_experience": <integer or null>,
  "required_languages": [{{"language": "<name>", "level": "<level or null>"}}],
  "seniority": "<level or unknown>",
  "role_summary": "<one sentence>"{tech_format}}}"""

_TECH_FORMAT = """,
  "required_technologies": ["<technology>", ...],
  "nice_to_have_technologies": ["<technology>", ...]"""


def output_schema(*, with_technologies: bool) -> dict[str, Any]:
    """JSON schema for Ollama's structured output (mirrors _FORMAT)."""
    strings = {"type": "array", "items": {"type": "string"}}
    properties: dict[str, Any] = {
        "work_mode": {"type": "string", "enum": ["remote", "hybrid", "office", "unknown"]},
        "min_years_experience": {"type": ["integer", "null"]},
        "required_languages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "language": {"type": "string"},
                    "level": {"type": ["string", "null"]},
                },
                "required": ["language", "level"],
            },
        },
        "seniority": {"type": "string", "enum": [*SENIORITY_LEVELS, "unknown"]},
        "role_summary": {"type": "string"},
    }
    if with_technologies:
        properties["required_technologies"] = strings
        properties["nice_to_have_technologies"] = strings
    return {"type": "object", "properties": properties, "required": list(properties)}


def build_prompt(listing: Listing, *, with_technologies: bool) -> str:
    rules = _RULES.format(tech_rules=_TECH_RULES if with_technologies else "")
    fmt = _FORMAT.format(tech_format=_TECH_FORMAT if with_technologies else "")
    # Fixed instructions first, the listing last (prefix cache, item 8).
    return (
        f"OUTPUT FORMAT\n{fmt}\n\n{rules}\n\nJOB LISTING\n"
        f"Title: {listing.title}\n"
        f"Company: {listing.company or 'unknown'}\n\n"
        f"{listing.description.strip()}\n"
    )


def fits(prompt: str, *, num_ctx: int, num_predict: int) -> bool:
    """Whether the prompt fits the explicit context window (item 2)."""
    estimated = (len(SYSTEM) + len(prompt)) / CHARS_PER_TOKEN
    return estimated + num_predict + 64 <= num_ctx


@dataclass
class Extraction:
    data: dict[str, Any] | None
    error: str | None
    result: ChatResult | None

    @property
    def ok(self) -> bool:
        return self.data is not None


def validate(raw: dict[str, Any], *, with_technologies: bool) -> tuple[dict[str, Any] | None, str | None]:
    """Coerce the model's JSON into the expected shape; reject what can't be."""
    out: dict[str, Any] = {}
    mode = str(raw.get("work_mode") or "unknown").strip().lower()
    out["work_mode"] = mode if mode in {"remote", "hybrid", "office", "unknown"} else "unknown"

    years = raw.get("min_years_experience")
    try:
        years = None if years in (None, "", "null") else int(float(years))
    except (TypeError, ValueError):
        years = None
    out["min_years_experience"] = years if years is None or 0 <= years <= 20 else None

    languages = []
    for item in raw.get("required_languages") or []:
        if isinstance(item, dict):
            name = str(item.get("language") or "").strip().lower()
            level = item.get("level")
        else:
            name, level = str(item).strip().lower(), None
        if name:
            languages.append({"language": name, "level": str(level).strip() if level else None})
    out["required_languages"] = languages

    level = str(raw.get("seniority") or "unknown").strip().lower()
    out["seniority"] = level if level in SENIORITY_LEVELS else "unknown"
    out["role_summary"] = str(raw.get("role_summary") or "").strip()[:300]

    if with_technologies:
        for key in ("required_technologies", "nice_to_have_technologies"):
            value = raw.get(key)
            if value is None:
                value = []
            if not isinstance(value, list):
                return None, f"{key} is not a list"
            out[key] = [str(item).strip() for item in value if str(item).strip()][:40]
    return out, None


ChatFn = Callable[..., ChatResult]


def extract(
    listing: Listing,
    *,
    base_url: str,
    model: str,
    num_ctx: int,
    num_predict: int,
    temperature: float,
    timeout_s: float,
    with_technologies: bool,
    chat_fn: ChatFn = chat,
) -> Extraction:
    prompt = build_prompt(listing, with_technologies=with_technologies)
    try:
        result = chat_fn(
            base_url,
            model,
            system=SYSTEM,
            prompt=prompt,
            num_ctx=num_ctx,
            num_predict=num_predict,
            temperature=temperature,
            timeout_s=timeout_s,
            json_schema=output_schema(with_technologies=with_technologies),
        )
    except OllamaError as exc:
        return Extraction(None, str(exc), None)
    parsed, error = parse_json_object(result.text)
    if parsed is None:
        return Extraction(None, error, result)
    data, error = validate(parsed, with_technologies=with_technologies)
    if result.prompt_tokens and result.prompt_tokens + num_predict > num_ctx:
        error = (error or "") + " prompt may have been truncated by Ollama"
    return Extraction(data, error, result)
