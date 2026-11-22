"""Shared fixtures: a temp config, a synthetic resume and a temp SQLite store.

Nothing here touches the network, Ollama, the real resume or the real databases.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Pt

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from jobby.config import load_config  # noqa: E402


@pytest.fixture(autouse=True)
def _no_jobby_env(monkeypatch):
    """Tests must not pick up demo or container settings from the shell."""
    for name in (
        "JOBBY_SAMPLE",
        "JOBBY_API_HOST",
        "JOBBY_OPEN_BROWSER",
        "JOBBY_TELEGRAM_TOKEN",
        "JOBBY_TELEGRAM_ALLOWED_IDS",
        "JOBBY_TELEGRAM_ENABLED",
        "TELEGRAM_BOT_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
from jobby.data.store import Store  # noqa: E402

# Paragraph indices of the synthetic resume (see build_resume).
P_NAME, P_CONTACT, P_SUMMARY_H, P_SUMMARY = 0, 1, 2, 3
P_SKILLS_H, P_SKILL_LANG, P_SKILL_TOOLS = 4, 5, 6
P_EXP_H, P_JOB, P_B1, P_B2, P_B3 = 7, 8, 9, 10, 11

SUMMARY = (
    "Backend developer with 4 years of experience building Python services "
    "and REST APIs on PostgreSQL."
)
BULLET_1 = "Developed Python microservices handling 2 million requests per day."
BULLET_2 = "Designed PostgreSQL schemas and optimized slow queries by 40%."
BULLET_3 = "Automated deployments with Docker and GitHub Actions for the team."


def build_resume(path: Path) -> Path:
    doc = Document()
    doc.add_heading("Jane Tester", level=1)
    doc.add_paragraph("jane@example.com | Warsaw")
    doc.add_heading("Summary", level=2)
    doc.add_paragraph(SUMMARY)
    doc.add_heading("Skills", level=2)
    for label, rest in (("Languages:", " Python, SQL, JavaScript"), ("Tools:", " Docker, Git, Linux")):
        para = doc.add_paragraph(style="List Bullet")
        bold = para.add_run(label)
        bold.bold = True
        bold.font.size = Pt(11)
        para.add_run(rest)
    doc.add_heading("Experience", level=2)
    doc.add_paragraph("Acme Corp, Software Engineer, 2020 - 2024")
    for text in (BULLET_1, BULLET_2, BULLET_3):
        para = doc.add_paragraph(style="List Bullet")
        run = para.add_run(text)
        run.italic = True
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Education"
    table.cell(0, 1).text = "BSc Computer Science"
    doc.save(str(path))
    return path


@pytest.fixture
def resume_docx(tmp_path: Path) -> Path:
    (tmp_path / "source").mkdir()
    return build_resume(tmp_path / "source" / "resume.docx")


@pytest.fixture
def cfg(tmp_path: Path, resume_docx: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    tag_aliases = PROJECT_DIR / "config" / "tag_aliases.yaml"
    (config_dir / "jobby.yaml").write_text(
        f"""
source:
  mode: duckdb
  path: {tmp_path / 'missing.duckdb'}
  table: dim_job_listings
storage:
  sqlite: {tmp_path / 'jobby.sqlite3'}
resume:
  source_path: {resume_docx}
  tag_aliases: {tag_aliases}
ollama:
  url: http://ollama.invalid:11434
  model: stub-model
  num_ctx: 8192
online_check:
  timeout_s: 1
api:
  open_browser: false
paths:
  resumes_dir: {tmp_path / 'resumes'}
  bench_dir: {tmp_path / 'bench'}
""",
        encoding="utf-8",
    )
    return load_config(config_dir / "jobby.yaml")


@pytest.fixture
def store(cfg):
    db = Store(cfg.storage.sqlite)
    yield db
    db.close()


def seed_result(store: Store, job_id: str, *, worth_it: str = "yes", chance: int = 70, **extra) -> None:
    defaults = dict(
        board="justjoin",
        title=f"Python Developer {job_id}",
        company="Acme",
        url=f"https://justjoin.it/job-offer/{job_id}",
        city="Warszawa",
        work_mode="remote",
        seniority="junior",
        role_summary="Build Python APIs on PostgreSQL.",
        extraction={"required_technologies": ["Python", "PostgreSQL"], "nice_to_have_technologies": ["Docker"]},
    )
    defaults.update(extra)
    store.save_result(
        job_id=job_id,
        description_chars=1200,
        worth_it=worth_it,
        chance=chance,
        reasoning="Matches the Python stack.",
        missing_required=[] if worth_it == "yes" else ["Kubernetes"],
        known_tags=["python", "postgresql"],
        model="stub",
        prompt_version="test",
        tags_hash="abc",
        **defaults,
    )
