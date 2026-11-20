"""The candidate's technologies.

They are extracted from the resume by the model once and written to
config/resume_tags.yaml, which the user then edits by hand. From then on the
file is the source of truth; the model is not asked again unless --refresh.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from ..config import Config, ConfigError
from ..ollama_client import OllamaError, chat, parse_json_object
from ..resume import resume_text
from ..tags import Tags

_SYSTEM = "You extract facts from a resume. You answer strictly in JSON and never invent facts."

_PROMPT = """\
OUTPUT FORMAT
{{"technologies": ["<technology>", ...]}}

RULES
- List only technologies, tools, frameworks and libraries the resume shows the
  candidate actually uses.
- Short canonical names as they appear on job boards (Python, SQL, Docker).
- Do not infer technologies from the field of study or from job titles.
- Do not include spoken languages or soft skills.
- Reply with the JSON object only.

RESUME
{resume}
"""

_HEADER = """\
# Technologies you know.
# Extracted from the resume by the model once; edit this list by hand.
# Only technologies you actually know belong here: anything missing is treated
# as unknown. Adding one re-decides listings rejected only because of it.

"""


def load(path: Path) -> list[str]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = raw.get("technologies") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ConfigError(f"{path}: expected a 'technologies' list")
    return [str(item).strip() for item in items if str(item).strip()]


def write(path: Path, technologies: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump({"technologies": technologies}, allow_unicode=True, sort_keys=False)
    path.write_text(_HEADER + body, encoding="utf-8")


def extract_from_resume(cfg: Config, base_url: str) -> list[str]:
    result = chat(
        base_url,
        cfg.ollama.model,
        system=_SYSTEM,
        prompt=_PROMPT.format(resume=resume_text(cfg.resume.source_path)),
        num_ctx=cfg.ollama.num_ctx,
        num_predict=max(cfg.ollama.num_predict, 400),
        temperature=cfg.ollama.temperature,
        timeout_s=cfg.ollama.timeout_s,
    )
    parsed, error = parse_json_object(result.text)
    if parsed is None or not isinstance(parsed.get("technologies"), list):
        raise OllamaError(f"tag extraction failed ({error}): {result.text[:300]}")
    return [str(item).strip() for item in parsed["technologies"] if str(item).strip()]


def known_technologies(cfg: Config, tags: Tags, *, base_url: str | None, refresh: bool = False) -> list[str]:
    """Canonical technologies the candidate knows, creating the file if needed."""
    path = cfg.resume.tags
    if refresh or not path.is_file():
        if base_url is None:
            raise ConfigError(f"{path} does not exist and Ollama is not available to create it")
        write(path, extract_from_resume(cfg, base_url))
    return sorted(tags.canonical_set(load(path)))


def tags_hash(technologies: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(technologies)).encode("utf-8")).hexdigest()[:16]
