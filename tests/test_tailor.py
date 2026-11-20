from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import pytest
from docx import Document

from conftest import (
    BULLET_1,
    BULLET_2,
    BULLET_3,
    P_B1,
    P_B2,
    P_B3,
    P_CONTACT,
    P_JOB,
    P_NAME,
    P_SKILL_LANG,
    P_SKILL_TOOLS,
    P_SUMMARY,
    SUMMARY,
    seed_result,
)
from jobby.data.store import FAILED, READY, REJECTED
from jobby.resume import resume_text
from jobby.tags import load_tags
from jobby.tailor import Guard, ResumeWorker, TailorError, make_tailor_fn, resume_file_name, tailor_resume
from jobby.tailor.docx_edit import bullet_blocks, describe
from jobby.tailor.tailor import build_prompt, parse_plan


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stub_chat(plan: dict | str, calls: list | None = None):
    def _chat(base_url, model, *, system, prompt, **kwargs):
        if calls is not None:
            calls.append({"base_url": base_url, "model": model, "system": system, "prompt": prompt, **kwargs})
        return plan if isinstance(plan, str) else json.dumps(plan)

    return _chat


@pytest.fixture
def guard(cfg):
    return Guard(resume_text(cfg.resume.source_path), tags=load_tags(cfg.resume.tag_aliases))


def _tailor(cfg, plan, tmp_path, **kwargs):
    defaults = dict(
        job_id="justjoin:https://justjoin.it/job-offer/acme-python-dev",
        company="Acme",
        title="Python Developer",
        description="We need a Python developer with PostgreSQL and Docker. Kubernetes is a plus.",
        technologies=["Python", "PostgreSQL", "Kubernetes"],
        out_dir=tmp_path / "out",
        chat_fn=stub_chat(plan),
        base_url="http://stub",
    )
    defaults.update(kwargs)
    return tailor_resume(cfg, **defaults)


# -- guard -----------------------------------------------------------------------

def test_guard_drops_new_technology(guard):
    reason = guard.check_rewrite(BULLET_3, "Automated deployments with Docker and Kubernetes for the team.")
    assert reason is not None and "Kubernetes" in reason


def test_guard_drops_new_technology_lowercase_vocab_and_symbols(guard):
    assert "terraform" not in guard.resume_text.lower()
    assert guard.check_rewrite(BULLET_3, "Automated deployments with Docker and k8s for the team.") is not None
    assert guard.check_rewrite(SUMMARY, SUMMARY.replace("Python", "C#")) is not None
    assert guard.check_rewrite(SUMMARY, SUMMARY.replace("PostgreSQL", "PostgreSQL and .NET")) is not None
    # tag vocabulary in lower case (aliases file): "aws" is a known tag value
    assert guard.check_rewrite(BULLET_3, "Automated deployments with Docker on aws for the team.") is not None


def test_guard_keeps_rephrase_of_existing_content(guard):
    new = "Built Python services and REST APIs on PostgreSQL as a backend developer with 4 years of experience."
    assert guard.check_rewrite(SUMMARY, new) is None


def test_guard_allows_alias_of_known_tag(guard):
    # The resume says JavaScript; mirroring the job's "JS" is not a new skill.
    old = "Languages: Python, SQL, JavaScript"
    assert guard.check_rewrite(old, "Languages: Python, SQL, JS") is None


def test_guard_rejects_changed_numbers(guard):
    reason = guard.check_rewrite(BULLET_2, "Designed PostgreSQL schemas and optimized slow queries by 60%.")
    assert reason is not None and "numbers" in reason
    reason = guard.check_rewrite(BULLET_1, "Developed Python microservices handling millions of requests per day.")
    assert reason is not None and "numbers" in reason


def test_guard_rejects_new_capitalized_names(guard):
    reason = guard.check_rewrite(BULLET_1, "Developed Python microservices at Google handling 2 million requests per day.")
    assert reason is not None and "Google" in reason


def test_guard_length_limits(guard):
    assert guard.check_rewrite(BULLET_1, "Python.") is not None
    assert guard.check_rewrite(BULLET_1, BULLET_1 + " " + "word " * 80) is not None


# -- document structure --------------------------------------------------------

def test_describe_finds_bullet_blocks_and_fixed_paragraphs(cfg):
    doc = Document(str(cfg.resume.source_path))
    infos = describe(doc)
    blocks = bullet_blocks(infos)
    assert sorted(blocks.values()) == [[P_SKILL_LANG, P_SKILL_TOOLS], [P_B1, P_B2, P_B3]]
    assert not infos[P_NAME].editable  # heading
    assert not infos[P_CONTACT].editable  # too short
    assert infos[P_SUMMARY].editable and infos[P_B1].editable


# -- tailoring ---------------------------------------------------------------------

def test_tailor_keeps_good_edits_drops_bad_ones(cfg, tmp_path):
    source_hash = _sha(cfg.resume.source_path)
    plan = {
        "rewrites": [
            {"index": P_SUMMARY, "text": "Backend developer with 4 years of experience building REST APIs and Python services on PostgreSQL."},
            {"index": P_B3, "text": "Automated deployments with Docker and Kubernetes for the team."},
            {"index": P_NAME, "text": "Jane Tester, Senior Engineer"},
            {"index": 99, "text": "whatever"},
        ],
        "reorders": [{"order": [P_B2, P_B1, P_B3]}],
    }
    result = _tailor(cfg, plan, tmp_path)
    assert _sha(cfg.resume.source_path) == source_hash  # source untouched
    assert result.path.is_file() and result.path.parent == tmp_path / "out"
    assert result.proposed == 5
    kept_types = sorted(edit["type"] for edit in result.kept)
    assert kept_types == ["reorder", "rewrite"]
    reasons = {edit.get("index"): edit["reason"] for edit in result.dropped}
    assert "Kubernetes" in reasons[P_B3]
    assert "fixed" in reasons[P_NAME]
    assert "unknown" in reasons[99]

    doc = Document(str(result.path))
    texts = [p.text for p in doc.paragraphs]
    assert texts[P_SUMMARY].startswith("Backend developer with 4 years of experience building REST APIs")
    assert texts[P_B1:P_B3 + 1] == [BULLET_2, BULLET_1, BULLET_3]  # reordered, B3 unchanged
    assert doc.tables[0].cell(0, 1).text == "BSc Computer Science"
    assert not list(result.path.parent.glob(".*partial*"))


def test_rewrite_preserves_run_formatting(cfg, tmp_path):
    plan = {"rewrites": [
        {"index": P_SKILL_LANG, "text": "Languages: Python, JavaScript, SQL"},
        {"index": P_B1, "text": "Developed Python microservices that handle 2 million requests per day."},
    ]}
    result = _tailor(cfg, plan, tmp_path)
    assert len(result.kept) == 2, result.dropped
    doc = Document(str(result.path))
    skill = doc.paragraphs[P_SKILL_LANG]
    assert skill.runs[0].text == "Languages:" and skill.runs[0].bold is True
    assert skill.runs[1].text == " Python, JavaScript, SQL" and not skill.runs[1].bold
    assert skill.style.name == "List Bullet"
    bullet = doc.paragraphs[P_B1]
    assert bullet.runs[0].italic is True
    assert bullet.text == "Developed Python microservices that handle 2 million requests per day."


def test_rewrite_that_would_merge_formatting_is_dropped(cfg, tmp_path):
    plan = {"rewrites": [{"index": P_SKILL_LANG, "text": "Programming: Python, JavaScript, SQL"}]}
    result = _tailor(cfg, plan, tmp_path)
    assert not result.kept
    assert any("Programming" in edit["reason"] or "formatting" in edit["reason"] for edit in result.dropped)


def test_all_edits_dropped_still_produces_unchanged_copy(cfg, tmp_path):
    plan = {"rewrites": [{"index": P_B3, "text": "Automated deployments with Kubernetes and Terraform for the team."}],
            "reorders": [{"order": [P_B1, P_SKILL_LANG]}]}
    result = _tailor(cfg, plan, tmp_path)
    assert not result.kept and len(result.dropped) == 3  # rewrite + one per touched block
    assert [p.text for p in Document(str(result.path)).paragraphs] == [
        p.text for p in Document(str(cfg.resume.source_path)).paragraphs
    ]


def test_unparseable_reply_raises_and_leaves_no_file(cfg, tmp_path):
    with pytest.raises(TailorError):
        _tailor(cfg, "Sure! Here are some ideas...", tmp_path)
    assert not any((tmp_path / "out").iterdir())


def test_model_called_with_explicit_context_and_no_thinking(cfg, tmp_path):
    calls: list = []
    _tailor(cfg, {"rewrites": []}, tmp_path, chat_fn=stub_chat({"rewrites": []}, calls))
    (call,) = calls
    assert call["num_ctx"] == cfg.ollama.num_ctx
    assert call["think"] is False and call["json_mode"] is True
    assert call["model"] == cfg.ollama.model
    assert f"[{P_SUMMARY}]" in call["system"] and "Kubernetes is a plus" in call["prompt"]


def test_long_description_is_truncated_to_fit(cfg):
    doc = Document(str(cfg.resume.source_path))
    infos = describe(doc)
    system, user, truncated = build_prompt(
        cfg, infos, title="T", company="C", technologies=["Python"], description="word " * 20000
    )
    assert truncated
    assert (len(system) + len(user)) / 3.0 + 1400 <= cfg.ollama.num_ctx


def test_parse_plan_tolerates_shapes():
    rewrites, reorders = parse_plan('```json\n{"rewrites":[{"index":"3","text":"x"}],"reorders":[[2,1]]}\n```')
    assert rewrites == [{"index": 3, "text": "x"}]
    assert reorders == [[2, 1]]


# -- file naming -----------------------------------------------------------------------

def test_file_name_basic_and_illegal_characters():
    assert resume_file_name("Acme", "Junior Python Developer", "12345") == "Acme - Junior Python Developer - 12345.docx"
    name = resume_file_name('Ac<me>: "Co"', "Dev/Ops | Lead?*\x07  \n Eng", "77")
    assert name == "Ac me Co - Dev Ops Lead Eng - 77.docx"
    for ch in '<>:"/\\|?*':
        assert ch not in name


def test_file_name_long_inputs_keep_unique_id():
    job_a = "justjoin:https://justjoin.it/job-offer/acme-python-dev-warszawa-python-aaaa1111"
    job_b = "justjoin:https://justjoin.it/job-offer/acme-python-dev-warszawa-python-bbbb2222"
    a = resume_file_name("A" * 200, "B" * 200, job_a)
    b = resume_file_name("A" * 200, "B" * 200, job_b)
    assert a != b and len(a) <= 120 and len(b) <= 120
    assert a.endswith(".docx") and " - justjoin-" in a
    assert resume_file_name("Acme", "Dev", job_a) == resume_file_name("Acme", "Dev", job_a)  # stable
    assert resume_file_name("", "", "42") == "42.docx"


# -- worker ----------------------------------------------------------------------------------

def _good_plan():
    return {"rewrites": [{"index": P_B1, "text": "Developed Python microservices that handle 2 million requests per day."}]}


def test_worker_happy_path(cfg, store):
    seed_result(store, "job-1", company="Acme", title="Python Dev")
    store.queue_resume(job_id="job-1", company="Acme", title="Python Dev", url="https://example.com/1")
    worker = ResumeWorker(store, make_tailor_fn(cfg, store, chat_fn=stub_chat(_good_plan()), base_url="http://stub"))
    assert worker.run_once() is True
    row = store.resume("job-1")
    assert row["status"] == READY and store.state("job-1") == READY
    path = Path(row["file_path"])
    assert path.is_file() and path.parent == cfg.paths.resumes_dir
    assert path.name == "Acme - Python Dev - job-1.docx"
    assert worker.run_once() is False  # queue empty


def test_worker_uses_stored_fields_when_source_db_missing(cfg, store):
    calls: list = []
    seed_result(store, "job-1", role_summary="Build Python APIs on PostgreSQL.")
    store.queue_resume(job_id="job-1", company="Acme", title="Python Dev", url=None)
    worker = ResumeWorker(store, make_tailor_fn(cfg, store, chat_fn=stub_chat(_good_plan(), calls), base_url="http://stub"))
    worker.run_once()
    assert "Role summary: Build Python APIs on PostgreSQL." in calls[0]["prompt"]
    assert "Required: Python, PostgreSQL" in calls[0]["prompt"]


def test_worker_failure_path_and_retry(cfg, store):
    seed_result(store, "job-1")
    store.queue_resume(job_id="job-1", company="Acme", title="Dev", url=None)

    def boom(*args, **kwargs):
        raise RuntimeError("ollama exploded")

    worker = ResumeWorker(store, make_tailor_fn(cfg, store, chat_fn=boom, base_url="http://stub"))
    assert worker.run_once() is True
    row = store.resume("job-1")
    assert row["status"] == FAILED and "ollama exploded" in row["error"]
    assert store.state("job-1") == FAILED
    assert not list(cfg.paths.resumes_dir.glob("*.docx"))

    assert store.retry_resume("job-1")
    worker.tailor_fn = make_tailor_fn(cfg, store, chat_fn=stub_chat(_good_plan()), base_url="http://stub")
    worker.run_once()
    assert store.resume("job-1")["status"] == READY
    assert store.resume("job-1")["attempts"] == 2


def test_worker_discards_file_when_rejected_meanwhile(cfg, store):
    seed_result(store, "job-1")
    store.queue_resume(job_id="job-1", company="Acme", title="Dev", url=None)
    produced = cfg.paths.resumes_dir / "x.docx"

    def tailor(job):
        store.reject(job["job_id"])  # user rejects while the model runs
        produced.parent.mkdir(parents=True, exist_ok=True)
        produced.write_bytes(b"docx")
        return produced

    ResumeWorker(store, tailor).run_once()
    assert store.state("job-1") == REJECTED
    assert store.resume("job-1") is None
    assert not produced.exists()


def test_worker_thread_wakes_on_demand(cfg, store):
    seed_result(store, "job-1")
    done = threading.Event()

    def tailor(job):
        path = cfg.paths.resumes_dir / "ok.docx"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"docx")
        done.set()
        return path

    worker = ResumeWorker(store, tailor, poll_s=30)  # long poll: only wake() can trigger it quickly
    worker.start()
    try:
        time.sleep(0.1)
        store.queue_resume(job_id="job-1", company="Acme", title="Dev", url=None)
        worker.wake()
        assert done.wait(5)
        deadline = time.time() + 5
        while store.resume("job-1")["status"] != READY and time.time() < deadline:
            time.sleep(0.02)
        assert store.resume("job-1")["status"] == READY
    finally:
        worker.stop()
    assert not worker.alive


def test_reorder_listing_whole_section_moves_only_bullets(cfg, tmp_path):
    # The model lists heading/job line too; only the bullet block is permuted.
    plan = {"reorders": [{"order": [P_JOB - 1, P_JOB, P_B3, P_B1, P_B2]}, {"order": [P_B1, P_B2]}]}
    result = _tailor(cfg, plan, tmp_path)
    assert [edit["order"] for edit in result.kept] == [[P_B3, P_B1, P_B2]]
    assert any("exactly once" in edit["reason"] for edit in result.dropped)
    texts = [p.text for p in Document(str(result.path)).paragraphs]
    assert texts[P_JOB] == "Acme Corp, Software Engineer, 2020 - 2024"
    assert texts[P_B1:P_B3 + 1] == [BULLET_3, BULLET_1, BULLET_2]
