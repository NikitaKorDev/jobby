"""Configuration loading for Jobby.

All tunables live in config/jobby.yaml. Relative paths resolve against the
project folder (the one that contains config/). Nothing is hard-coded here
beyond the defaults required to read that file.

Environment overrides, for containers and one-off runs:
  JOBBY_SAMPLE             run as a sample candidate (see apply_sample)
  JOBBY_API_HOST           api.host (a container needs 0.0.0.0)
  JOBBY_OPEN_BROWSER       api.open_browser (0/1)
  OLLAMA_URL               Ollama base URL(s) to try first, comma-separated
  JOBBY_TELEGRAM_TOKEN     bot token from @BotFather (also TELEGRAM_BOT_TOKEN)
  JOBBY_TELEGRAM_ALLOWED_IDS  comma-separated Telegram user IDs (overrides the config)
  JOBBY_TELEGRAM_ENABLED   start the bot with the API (0/1)

A gitignored ``.env`` file in the project folder is loaded by the entry points
(``main.py`` and ``python -m jobby``) before this module reads the environment.
Real environment variables take precedence over the file.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config" / "jobby.yaml"
DEFAULT_ENV_PATH = PROJECT_DIR / ".env"

# Boards that list jobs in Poland (job-market-analysis board names). Every
# other board is "foreign". Overridden by search.polish_boards.
DEFAULT_POLISH_BOARDS = ("justjoin", "nofluff", "nofluffjobs", "bulldogjobs", "pracuj", "praca", "olx")
FOREIGN = "foreign"
POLISH = "polish"


class ConfigError(RuntimeError):
    """Raised when configuration is missing or invalid."""


def load_env_file(path: str | Path | None = None) -> Path | None:
    """Load ``KEY=VALUE`` lines from a .env file into ``os.environ``.

    The entry points call this before ``load_config``. Real environment
    variables win, so a one-off ``JOBBY_TELEGRAM_TOKEN=... python main.py``
    still overrides the file. Returns the file that was read, or ``None`` when
    it does not exist.
    """
    env_path = Path(path).expanduser() if path else DEFAULT_ENV_PATH
    if not env_path.is_file():
        return None

    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key[0].isdigit() or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        else:
            # An unquoted " # comment" is not part of the value.
            comment = value.find(" #")
            if comment != -1:
                value = value[:comment].rstrip()
        os.environ.setdefault(key, value)
    return env_path


@dataclass(frozen=True)
class SourceConfig:
    mode: str
    path: Path
    table: str


@dataclass(frozen=True)
class StorageConfig:
    sqlite: Path


@dataclass(frozen=True)
class ResumeConfig:
    source_path: Path
    criteria: Path
    tag_aliases: Path
    tags: Path


@dataclass(frozen=True)
class OllamaConfig:
    url: str
    model: str
    num_ctx: int
    num_predict: int
    temperature: float
    timeout_s: float


@dataclass(frozen=True)
class TailorConfig:
    # Model for resume tailoring; None = ollama.model. A larger model writes
    # better edits but is slower, and tailoring runs one resume at a time.
    model: str | None
    num_predict: int
    min_rewrites: int
    max_rewrites: int


@dataclass(frozen=True)
class BatchConfig:
    max_per_run: int | None
    # Most recent posting date first; the fit band only orders listings
    # posted on the same day. False: fit band first, newest within a band.
    newest_first: bool
    # Listings from foreign (non-Polish) boards are evaluated before Polish ones.
    foreign_first: bool = True


@dataclass(frozen=True)
class SearchConfig:
    # Exclude a listing outright when its description asks for at least this
    # many years of experience (strong evidence only; the determinator applies
    # the stricter criteria.yaml limit later).
    exclude_min_years: int
    # A technology seen in at least this many listings' tags is part of the
    # vocabulary used to find technologies in titles and descriptions.
    vocabulary_min_listings: int
    # Boards that list jobs in Poland, lowercase; every other board is foreign.
    polish_boards: tuple[str, ...] = DEFAULT_POLISH_BOARDS

    def origin(self, board: str | None) -> str:
        """'foreign' for a known board outside polish_boards, else 'polish'."""
        name = (board or "").strip().lower()
        return FOREIGN if name and name not in self.polish_boards else POLISH


@dataclass(frozen=True)
class DeterminatorConfig:
    # Where required / nice technologies come from when the board gives no
    # lists: "llm" = the Ollama model's extraction, "logreg" = the small
    # trained model in tech_model (jobby/determinator/tech_model.py).
    tech_extractor: str
    tech_model: Path


@dataclass(frozen=True)
class Criteria:
    work_modes_allowed: tuple[str, ...]
    languages_allowed: tuple[str, ...]
    seniority_allowed: tuple[str, ...]
    max_years_experience: int | None
    max_missing_required: int


@dataclass(frozen=True)
class OnlineCheckConfig:
    timeout_s: float
    user_agent: str


@dataclass(frozen=True)
class ApiConfig:
    host: str
    port: int
    open_browser: bool


@dataclass(frozen=True)
class PathsConfig:
    resumes_dir: Path
    bench_dir: Path


@dataclass(frozen=True)
class TelegramConfig:
    # The bot starts with the API when enabled and a token is present.
    enabled: bool
    token: str | None
    # Telegram user IDs allowed to use the bot. Empty means nobody.
    allowed_user_ids: tuple[int, ...]
    # Jobby HTTP API the bot talks to (defaults to the local api.port).
    api_url: str
    poll_timeout_s: float


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    storage: StorageConfig
    resume: ResumeConfig
    ollama: OllamaConfig
    tailor: TailorConfig
    batch: BatchConfig
    search: SearchConfig
    determinator: DeterminatorConfig
    online_check: OnlineCheckConfig
    api: ApiConfig
    telegram: TelegramConfig
    paths: PathsConfig
    config_path: Path
    project_dir: Path


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name) or {}
    if not isinstance(value, dict):
        raise ConfigError(f"config section '{name}' must be a mapping")
    return value


def _path(value: Any, root: Path, what: str) -> Path:
    if not value:
        raise ConfigError(f"missing path for '{what}'")
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (root / path).resolve()


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _telegram_ids(value: Any, what: str) -> tuple[int, ...]:
    """Parse a YAML list or a comma/space separated string of Telegram user IDs."""
    if value is None or value == "":
        return ()
    if isinstance(value, (str, int)):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        raise ConfigError(f"{what} must be a list of Telegram user IDs")

    ids: list[int] = []
    for item in value:
        for part in str(item).replace(",", " ").split():
            try:
                ids.append(int(part))
            except ValueError as exc:
                raise ConfigError(f"{what}: {part!r} is not a Telegram user ID") from exc
    return tuple(dict.fromkeys(ids))


def load_config(path: str | Path | None = None, *, sample: str | None = None) -> Config:
    """Read jobby.yaml; ``sample`` (or JOBBY_SAMPLE) switches to a sample candidate."""
    config_path = Path(path).expanduser().resolve() if path else DEFAULT_CONFIG_PATH
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{config_path}: top level must be a mapping")
    root = config_path.parent.parent

    source = _section(raw, "source")
    storage = _section(raw, "storage")
    resume = _section(raw, "resume")
    ollama = _section(raw, "ollama")
    batch = _section(raw, "batch")
    tailor = _section(raw, "tailor")
    search = _section(raw, "search")
    determinator = _section(raw, "determinator")
    online = _section(raw, "online_check")
    api = _section(raw, "api")
    telegram = _section(raw, "telegram")
    paths = _section(raw, "paths")

    tech_extractor = str(determinator.get("tech_extractor", "llm")).strip().lower()
    if tech_extractor not in {"llm", "logreg"}:
        raise ConfigError(f"determinator.tech_extractor must be 'llm' or 'logreg', got {tech_extractor!r}")

    mode = str(source.get("mode", "fixture")).strip().lower()
    if mode not in {"fixture", "duckdb"}:
        raise ConfigError(f"source.mode must be 'fixture' or 'duckdb', got {mode!r}")

    max_per_run = batch.get("max_per_run")
    if max_per_run is not None:
        max_per_run = int(max_per_run)
        if max_per_run <= 0:
            raise ConfigError("batch.max_per_run must be a positive integer or null")

    api_host = os.environ.get("JOBBY_API_HOST") or str(api.get("host", "127.0.0.1"))
    api_port = int(api.get("port", 8000))
    telegram_token = (
        os.environ.get("JOBBY_TELEGRAM_TOKEN")
        or os.environ.get("TELEGRAM_BOT_TOKEN")
        or str(telegram.get("token") or "")
    ).strip() or None
    telegram_allowed = _telegram_ids(
        os.environ.get("JOBBY_TELEGRAM_ALLOWED_IDS")
        if os.environ.get("JOBBY_TELEGRAM_ALLOWED_IDS")
        else telegram.get("allowed_user_ids"),
        "telegram.allowed_user_ids",
    )
    # The bot always talks to the API over loopback, even when the API binds 0.0.0.0.
    loopback = "127.0.0.1" if api_host in {"", "0.0.0.0", "::"} else api_host
    telegram_api_url = str(
        telegram.get("api_url") or f"http://{loopback}:{api_port}/api"
    ).rstrip("/")

    cfg = Config(
        source=SourceConfig(
            mode=mode,
            path=(
                _path(source.get("fixture_path", "fixtures/sample.duckdb"), root, "source.fixture_path")
                if mode == "fixture"
                else _path(source.get("path"), root, "source.path")
            ),
            table=str(source.get("table", "dim_job_listings")),
        ),
        storage=StorageConfig(
            sqlite=_path(storage.get("sqlite"), root, "storage.sqlite"),
        ),
        resume=ResumeConfig(
            source_path=_path(resume.get("source_path"), root, "resume.source_path"),
            criteria=_path(resume.get("criteria", "config/criteria.yaml"), root, "resume.criteria"),
            tag_aliases=_path(resume.get("tag_aliases", "config/tag_aliases.yaml"), root, "resume.tag_aliases"),
            tags=_path(resume.get("tags", "config/resume_tags.yaml"), root, "resume.tags"),
        ),
        ollama=OllamaConfig(
            url=str(ollama.get("url", "auto")),
            model=str(ollama.get("model", "qwen3.5:2b")),
            num_ctx=int(ollama.get("num_ctx", 8192)),
            num_predict=int(ollama.get("num_predict", 320)),
            temperature=float(ollama.get("temperature", 0)),
            timeout_s=float(ollama.get("timeout_s", 900)),
        ),
        tailor=TailorConfig(
            model=(str(tailor["model"]).strip() or None) if tailor.get("model") else None,
            num_predict=int(tailor.get("num_predict", 1400)),
            min_rewrites=int(tailor.get("min_rewrites", 3)),
            max_rewrites=int(tailor.get("max_rewrites", 6)),
        ),
        batch=BatchConfig(
            max_per_run=max_per_run,
            newest_first=bool(batch.get("newest_first", True)),
            foreign_first=bool(batch.get("foreign_first", True)),
        ),
        search=SearchConfig(
            exclude_min_years=int(search.get("exclude_min_years", 4)),
            vocabulary_min_listings=int(search.get("vocabulary_min_listings", 5)),
            polish_boards=(
                _str_tuple(search["polish_boards"], "search.polish_boards")
                if search.get("polish_boards") is not None
                else DEFAULT_POLISH_BOARDS
            ),
        ),
        determinator=DeterminatorConfig(
            tech_extractor=tech_extractor,
            tech_model=_path(determinator.get("tech_model", "models/tech_extractor.json"), root, "determinator.tech_model"),
        ),
        online_check=OnlineCheckConfig(
            timeout_s=float(online.get("timeout_s", 4)),
            user_agent=str(online.get("user_agent", "Mozilla/5.0 (compatible; Jobby/0.1)")),
        ),
        api=ApiConfig(
            host=api_host,
            port=api_port,
            open_browser=_env_bool("JOBBY_OPEN_BROWSER", bool(api.get("open_browser", True))),
        ),
        telegram=TelegramConfig(
            enabled=_env_bool("JOBBY_TELEGRAM_ENABLED", bool(telegram.get("enabled", True))),
            token=telegram_token,
            allowed_user_ids=telegram_allowed,
            api_url=telegram_api_url,
            poll_timeout_s=float(telegram.get("poll_timeout_s", 30)),
        ),
        paths=PathsConfig(
            resumes_dir=_path(paths.get("resumes_dir", "resumes"), root, "paths.resumes_dir"),
            bench_dir=_path(paths.get("bench_dir", "bench"), root, "paths.bench_dir"),
        ),
        config_path=config_path,
        project_dir=root,
    )
    sample = sample or os.environ.get("JOBBY_SAMPLE", "").strip() or None
    return apply_sample(cfg, sample) if sample else cfg


def available_samples(project_dir: Path) -> list[str]:
    folder = project_dir / "samples"
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if (p / "resume.docx").is_file())


def apply_sample(cfg: Config, name: str) -> Config:
    """Run as a fictional sample candidate from samples/<name>/ (demo mode).

    The candidate's resume, technologies and criteria come from the sample
    folder; listings come from the demo database; results and tailored resumes
    go to data/demo/<name>/, so a sample never touches your own data.

    The pre-search years cut-off is lifted: the demo has a dozen listings, so
    each one reaches the determinator and the sample's criteria alone decide.
    """
    folder = cfg.project_dir / "samples" / name
    if not (folder / "resume.docx").is_file():
        known = ", ".join(available_samples(cfg.project_dir)) or "none found"
        raise ConfigError(f"unknown sample {name!r}; available: {known}")
    out = cfg.project_dir / "data" / "demo" / name
    return replace(
        cfg,
        source=replace(cfg.source, mode="fixture", path=cfg.project_dir / "fixtures" / "sample.duckdb"),
        storage=StorageConfig(sqlite=out / "jobby.sqlite3"),
        resume=replace(
            cfg.resume,
            source_path=folder / "resume.docx",
            tags=folder / "resume_tags.yaml",
            criteria=folder / "criteria.yaml",
        ),
        search=replace(cfg.search, exclude_min_years=99),
        # The demo must not depend on a locally trained (gitignored) model file.
        determinator=replace(cfg.determinator, tech_extractor="llm"),
        paths=replace(cfg.paths, resumes_dir=out / "resumes", bench_dir=out / "bench"),
    )


SENIORITY_LEVELS = ("intern", "junior", "mid", "senior", "lead", "expert", "manager")


def _str_tuple(value: Any, what: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ConfigError(f"criteria '{what}' must be a list")
    return tuple(str(item).strip().lower() for item in value if str(item).strip())


def load_criteria(cfg: Config) -> Criteria:
    """Read config/criteria.yaml (the rules the determinator applies in Python)."""
    path = cfg.resume.criteria
    if not path.is_file():
        raise ConfigError(f"criteria file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    seniority = _str_tuple(raw.get("seniority_allowed"), "seniority_allowed")
    unknown = [level for level in seniority if level not in SENIORITY_LEVELS]
    if unknown:
        raise ConfigError(f"{path}: unknown seniority level(s) {unknown}; use {SENIORITY_LEVELS}")
    modes = _str_tuple(raw.get("work_modes_allowed"), "work_modes_allowed")
    bad_modes = [mode for mode in modes if mode not in {"remote", "hybrid", "office"}]
    if bad_modes:
        raise ConfigError(f"{path}: work_modes_allowed must use remote / hybrid / office")
    years = raw.get("max_years_experience")
    missing = raw.get("max_missing_required", 0)
    try:
        missing = int(missing)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{path}: max_missing_required must be an integer") from exc
    if missing < 0:
        raise ConfigError(f"{path}: max_missing_required must be >= 0")
    return Criteria(
        work_modes_allowed=modes,
        languages_allowed=_str_tuple(raw.get("languages_allowed"), "languages_allowed"),
        seniority_allowed=seniority,
        max_years_experience=None if years is None else int(years),
        max_missing_required=missing,
    )


def _default_gateway() -> str | None:
    """Return the WSL default gateway (the Windows host) if it can be read."""
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) > 2 and fields[1] == "00000000":
                hex_ip = fields[2]
                return socket.inet_ntoa(bytes.fromhex(hex_ip)[::-1])
    except OSError:
        return None
    return None


def ollama_candidates(cfg: Config) -> list[str]:
    """Ordered base URLs to try when ollama.url is 'auto'."""
    explicit = cfg.ollama.url.strip().rstrip("/")
    if explicit and explicit.lower() != "auto":
        return [explicit]
    candidates: list[str] = []
    env_url = os.environ.get("OLLAMA_URL") or os.environ.get("OLLAMA_HOST") or ""
    for item in env_url.split(","):
        item = item.strip()
        if not item:
            continue
        if "://" not in item:
            item = f"http://{item}"
        candidates.append(item.rstrip("/"))
    candidates.append("http://localhost:11434")
    gateway = _default_gateway()
    if gateway:
        candidates.append(f"http://{gateway}:11434")
    seen: list[str] = []
    for item in candidates:
        if item not in seen:
            seen.append(item)
    return seen


def resolve_ollama_url(cfg: Config, *, timeout_s: float = 2.0) -> str:
    """Find a reachable Ollama base URL; raise ConfigError if none answers."""
    import httpx

    candidates = ollama_candidates(cfg)
    for base in candidates:
        try:
            response = httpx.get(f"{base}/api/tags", timeout=timeout_s)
            if response.status_code == 200:
                return base
        except httpx.HTTPError:
            continue
    raise ConfigError(
        "Ollama is not reachable. Tried: "
        + ", ".join(candidates)
        + ". Start Ollama (Windows host for WSL) and/or set ollama.url in config/jobby.yaml."
    )
