"""Normalization, pre-search, decision rules and the batch runner.

No network, no Ollama: the model is a stub returning canned JSON.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from jobby.config import Criteria, StorageConfig, load_config
from jobby.data.duck import Listing
from jobby.data.store import Store
from jobby.determinator import runner as runner_mod
from jobby.determinator.decide import Facts, decide
from jobby.determinator.extract import build_prompt, validate
from jobby.ollama_client import ChatResult
from jobby.search.index import rank
from jobby.search.normalize import (
    build_vocabulary,
    canonical_techs,
    identity_key,
    levels_in,
    min_years,
    split_tag,
    work_mode_from_text,
)
from jobby.tags import Tags

TAGS = Tags(
    aliases={"js": "javascript", "python 3": "python", "postgres": "postgresql", "k8s": "kubernetes"},
    ignore=frozenset({"english", "agile", "jira"}),
)
CRITERIA = Criteria(
    work_modes_allowed=("remote",),
    languages_allowed=("polish", "english"),
    seniority_allowed=("intern", "junior", "mid"),
    max_years_experience=2,
    max_missing_required=0,
)
KNOWN = ["python", "sql", "docker", "pandas"]


# -- normalization -----------------------------------------------------------------
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Python / Bash / Go", ["python", "bash", "go"]),
        ("Python preferred)", ["python"]),
        ("CI/CD", ["ci/cd"]),
        ("PL/SQL", ["pl/sql"]),
        ("C++", ["c++"]),
        ("Coding (Go/Python/Java preferred)", ["coding", "go", "python", "java"]),
    ],
)
def test_split_tag(raw, expected):
    assert split_tag(raw) == expected


def test_canonical_techs_drops_languages_and_ignored():
    assert canonical_techs(["Python 3", "English B2", "JS", "Agile", "angielski"], TAGS) == ["python", "javascript"]


def test_levels_in_title():
    assert levels_in("Junior/Mid Python Developer") == ["junior", "mid"]
    assert levels_in("Staż w dziale IT") == ["intern"]
    assert levels_in("SAP SuccessFactors Consultant") == []  # "cto" inside a word
    assert levels_in("Senior Python Developer") == ["senior"]


def test_min_years():
    assert min_years("Min. 3 years of commercial experience with Python") == 3
    assert min_years("co najmniej 2 lata doświadczenia w pracy") == 2
    assert min_years("We have been on the market for 15 years.") is None


def test_work_mode_from_text():
    assert work_mode_from_text("Praca w 100% zdalna") == "remote"
    assert work_mode_from_text("Praca hybrydowa, 2 dni w biurze") == "hybrid"
    assert work_mode_from_text("Praca zdalna lub hybrydowa") is None  # ambiguous
    assert work_mode_from_text("Praca stacjonarna w Krakowie") == "office"


def test_identity_key_ignores_company_suffix_and_gender_marker():
    assert identity_key("Acme Sp. z o.o.", "Python Developer (k/m)") == identity_key("ACME", "Python Developer")


def test_vocabulary_skips_ambiguous_words_in_text():
    vocab = build_vocabulary([["Python", "Go"]] * 5, TAGS, min_listings=5)
    found = vocab.find("We go fast with Python and Kubernetes")
    assert "python" in found and "go" not in found


# -- search ---------------------------------------------------------------------------
def _listing(job_id, title, *, description="Python SQL praca w 100% zdalna", **kw) -> Listing:
    base = dict(job_id=job_id, url=f"https://example.com/{job_id}", title=title, company="Acme",
                description=description, technologies=("Python", "SQL"), board="justjoin",
                date_posted="2026-11-15")
    base.update(kw)
    return Listing(**base)


def _cfg(tmp_path: Path):
    cfg = load_config()
    return dataclasses.replace(cfg, storage=StorageConfig(sqlite=tmp_path / "jobby.sqlite3"))


def test_rank_excludes_on_strong_evidence_and_keeps_unknowns(tmp_path):
    cfg = _cfg(tmp_path)
    items = [
        _listing("a", "Junior Python Developer", work_mode="remote"),
        _listing("b", "Senior Python Developer"),
        _listing("c", "Python Developer", work_mode="hybrid",
                 description="Python SQL, hybrid work 2 days in the office"),
        _listing("d", "Python Developer", description="Python SQL. Work mode not stated."),
        _listing("e", "Python Developer", description="Python SQL, min. 6 years of experience required"),
    ]
    ranked = {r.features.job_id: r for r in rank(items, tags=TAGS, known=KNOWN, criteria=CRITERIA, cfg=cfg)}
    assert ranked["a"].excluded is None and ranked["a"].band in {"A", "B"}
    assert ranked["b"].excluded == "title says senior"
    assert ranked["c"].excluded.startswith("work mode is hybrid")
    assert ranked["d"].excluded is None  # unknown work mode stays in
    assert ranked["e"].excluded.startswith("asks for 6+")


def test_rank_merges_cross_board_duplicates_only_with_similar_descriptions(tmp_path):
    cfg = _cfg(tmp_path)
    text = "Python SQL developer building data pipelines for retail analytics clients " * 5
    other = "Completely different scope: embedded firmware drivers and hardware bring-up " * 5
    items = [
        _listing("x1", "Python Developer", description=text, board="justjoin"),
        _listing("x2", "Python Developer", description=text, board="nofluff"),
        _listing("x3", "Python Developer", description=other, board="nofluff"),
    ]
    ranked = {r.features.job_id: r for r in rank(items, tags=TAGS, known=KNOWN, criteria=CRITERIA, cfg=cfg)}
    dups = [job for job in ("x1", "x2") if ranked[job].dup_of]
    assert len(dups) == 1
    assert ranked["x3"].dup_of is None


# -- decision ---------------------------------------------------------------------------
def _order(tmp_path, items, **batch):
    cfg = _cfg(tmp_path)
    cfg = dataclasses.replace(cfg, batch=dataclasses.replace(cfg.batch, **batch))
    return [r.features.job_id for r in rank(items, tags=TAGS, known=KNOWN, criteria=CRITERIA, cfg=cfg)]


def _order_items():
    strong = dict(title="Junior Python Developer", work_mode="remote")  # band A
    weak = dict(title="Java Developer", technologies=("Java",),  # band D
                description="Java Spring services. Work mode not stated.")
    rows = [
        ("pl-new-weak", "justjoin", "2026-11-23", weak),
        ("pl-old-strong", "nofluff", "2026-11-01", strong),
        ("fx-old-strong", "himalayas", "2026-11-01", strong),
        ("fx-new-weak", "wellfound", "2026-11-22", weak),
        ("fx-new-strong", "euremotejobs", "2026-11-22", strong),
        ("fx-undated", "remoteok", None, strong),
    ]
    # A different company and description each, so none is a duplicate of another.
    return [
        _listing(job_id, kw["title"], board=board, date_posted=day, company=f"Company {job_id}",
                 **{k: (f"{v} Ref {job_id}." if k == "description" else v) for k, v in kw.items() if k != "title"})
        for job_id, board, day, kw in rows
    ]


def test_order_foreign_first_then_newest(tmp_path):
    assert _order(tmp_path, _order_items()) == [
        "fx-new-strong", "fx-new-weak", "fx-old-strong", "fx-undated",  # foreign: newest day, band within a day
        "pl-new-weak", "pl-old-strong",
    ]


def test_order_band_first_when_newest_first_is_off(tmp_path):
    assert _order(tmp_path, _order_items(), newest_first=False) == [
        "fx-new-strong", "fx-old-strong", "fx-undated", "fx-new-weak",
        "pl-old-strong", "pl-new-weak",
    ]


def test_order_without_foreign_first(tmp_path):
    assert _order(tmp_path, _order_items(), foreign_first=False)[:2] == ["pl-new-weak", "fx-new-strong"]


def test_origin_follows_polish_boards(tmp_path):
    search = _cfg(tmp_path).search
    assert search.origin("justjoin") == "polish" and search.origin("NoFluff") == "polish"
    assert search.origin("himalayas") == "foreign" and search.origin("workremotely_eu") == "foreign"
    assert search.origin(None) == "polish"  # unknown board: never jumps the queue


def test_decide_rules():
    facts = Facts(title="Junior Python Developer", required_board=["python", "sql"], nice_board=["docker"],
                  levels=["junior"], levels_source="field", work_mode="remote", work_mode_source="field",
                  model={"required_languages": [{"language": "english"}], "role_summary": "Builds APIs."})
    d = decide(facts, tags=TAGS, known=KNOWN, criteria=CRITERIA)
    assert d.worth_it == "yes" and d.missing_required == [] and d.role_summary == "Builds APIs."

    missing = dataclasses.replace(facts, required_board=["python", "django"])
    d = decide(missing, tags=TAGS, known=KNOWN, criteria=CRITERIA)
    assert d.worth_it == "no" and d.missing_required == ["django"]
    allow_one = dataclasses.replace(CRITERIA, max_missing_required=1)
    assert decide(missing, tags=TAGS, known=KNOWN, criteria=allow_one).worth_it == "yes"

    german = dataclasses.replace(facts, model={"required_languages": [{"language": "niemiecki"}]})
    assert "requires german" in decide(german, tags=TAGS, known=KNOWN, criteria=CRITERIA).reasons_no

    hybrid = dataclasses.replace(facts, work_mode=None, work_mode_source=None, model={"work_mode": "hybrid"})
    assert decide(hybrid, tags=TAGS, known=KNOWN, criteria=CRITERIA).worth_it == "no"

    years = dataclasses.replace(facts, model={"min_years_experience": 3})
    assert decide(years, tags=TAGS, known=KNOWN, criteria=CRITERIA).reasons_no == ["asks for 3+ years"]


def test_decide_uses_model_technologies_when_board_has_none():
    facts = Facts(title="Developer", required_board=None,
                  model={"required_technologies": ["Python 3", "English", "Postgres"]})
    d = decide(facts, tags=TAGS, known=KNOWN, criteria=CRITERIA)
    assert d.missing_required == ["postgresql"]  # English is not a technology


def test_validate_coerces_model_output():
    data, error = validate(
        {"work_mode": "Remote", "min_years_experience": "3", "required_languages": ["English"],
         "seniority": "Junior", "role_summary": "x", "required_technologies": ["Python"]},
        with_technologies=True,
    )
    assert error is None
    assert data["work_mode"] == "remote" and data["min_years_experience"] == 3
    assert data["required_languages"] == [{"language": "english", "level": None}]
    assert data["nice_to_have_technologies"] == []
    assert validate({"required_technologies": "Python"}, with_technologies=True)[0] is None


def test_prompt_keeps_listing_last():
    prompt = build_prompt(_listing("a", "Junior Python Developer"), with_technologies=True)
    assert prompt.index("OUTPUT FORMAT") < prompt.index("JOB LISTING")
    assert "required_technologies" in prompt
    assert "required_technologies" not in build_prompt(_listing("a", "T"), with_technologies=False)


# -- runner ----------------------------------------------------------------------------------
def _source_db(path: Path) -> None:
    conn = duckdb.connect(str(path))
    conn.execute(
        """
        create table dim_job_listings (
            job_id varchar, job_board varchar, url varchar, company varchar, title varchar,
            city varchar, description varchar, technologies varchar[], seniority varchar,
            work_mode varchar, date_posted date, effective_from date, is_current boolean,
            technologies_required varchar[], technologies_nice varchar[], seniority_levels varchar[]
        )
        """
    )
    rows = [
        ("fit", "Junior Python Developer", ["Python", "SQL"], ["Python", "SQL"], ["Docker"], "remote"),
        ("gap", "Junior Python Developer (Django)", ["Python", "Django"], ["Python", "Django"], [], "remote"),
        ("untyped", "Junior Data Analyst", ["Python"], None, None, None),
        ("old", "Senior Python Developer", ["Python"], ["Python"], [], "remote"),
    ]
    for job_id, title, techs, req, nice, mode in rows:
        conn.execute(
            "insert into dim_job_listings values (?, 'justjoin', ?, 'Co ' || ?, ?, 'Remote', ?, ?, "
            "'junior', ?, ?, ?, true, ?, ?, ?)",
            [job_id, f"https://example.com/{job_id}", job_id, title,
             f"{title}. Python SQL. Praca w 100% zdalna. Opis stanowiska {job_id}.", techs, mode,
             date(2026, 11, 15), date(2026, 11, 15), req, nice, ["junior"]],
        )
    conn.close()


def _test_config(tmp_path: Path, db: Path, tags_file: Path, *, tech_extractor: str, tech_model: Path | None = None):
    """The real config with the test's own source, storage, tags and strict criteria
    (never the user's criteria.yaml or model files)."""
    criteria = tmp_path / "criteria.yaml"
    criteria.write_text(
        "work_modes_allowed: [remote]\nlanguages_allowed: [polish, english]\n"
        "seniority_allowed: [intern, junior, mid]\nmax_years_experience: 2\nmax_missing_required: 0\n",
        encoding="utf-8",
    )
    cfg = load_config()
    return dataclasses.replace(
        cfg,
        source=dataclasses.replace(cfg.source, mode="duckdb", path=db),
        storage=StorageConfig(sqlite=tmp_path / "jobby.sqlite3"),
        resume=dataclasses.replace(cfg.resume, tags=tags_file, criteria=criteria),
        determinator=dataclasses.replace(
            cfg.determinator, tech_extractor=tech_extractor, tech_model=tech_model or tmp_path / "missing.json"
        ),
    )


def test_runner_end_to_end(tmp_path, monkeypatch):
    db = tmp_path / "source.duckdb"
    _source_db(db)
    tags_file = tmp_path / "resume_tags.yaml"
    tags_file.write_text("technologies: [Python, SQL, Docker]\n", encoding="utf-8")
    cfg = _test_config(tmp_path, db, tags_file, tech_extractor="llm")
    monkeypatch.setattr(runner_mod, "resolve_ollama_url", lambda cfg: "http://stub")
    calls: list[str] = []

    def fake_chat(base_url, model, *, system, prompt, **kwargs):
        calls.append(prompt)
        payload = {"work_mode": "remote", "min_years_experience": None, "required_languages": [],
                   "seniority": "junior", "role_summary": "Stub role."}
        if "required_technologies" in prompt:
            payload.update(required_technologies=["Python"], nice_to_have_technologies=[])
        return ChatResult(text=json.dumps(payload), wall_s=0.01, metrics={})

    logs: list[str] = []
    summary = runner_mod.run(cfg, chat_fn=fake_chat, log=logs.append)
    assert summary["counts"] == {"yes": 2, "no": 1, "rules_only": 1, "failed": 0, "skipped": 0, "tech_model": 0}
    assert len(calls) == 2  # "gap" was decided by the rules alone, "old" excluded

    with Store(cfg.storage.sqlite) as store:
        yes = {row["job_id"] for row in store.worth_it_listings()}
        assert yes == {"fit", "untyped"}
        gap = store.result("gap")
        assert gap["eval_status"] == "rules_only" and gap["missing_required"] == ["django"]
        assert store.search_rows(["old"])[0]["excluded"] == "title says senior"

    # Second run: nothing left to do.
    assert runner_mod.run(cfg, chat_fn=fake_chat, log=logs.append)["todo"] == 0

    # Item 6: learning Django sends "gap" back for a model evaluation.
    tags_file.write_text("technologies: [Python, SQL, Docker, Django]\n", encoding="utf-8")
    calls.clear()
    summary = runner_mod.run(cfg, chat_fn=fake_chat, log=logs.append)
    assert summary["redecided"] == (0, 1)
    assert len(calls) == 1
    with Store(cfg.storage.sqlite) as store:
        assert store.result("gap")["worth_it"] == "yes"


# -- tech model (jobby/determinator/tech_model.py) -------------------------------------
def _tech_model_file(path: Path) -> Path:
    """A hand-made model: python/django required, docker nice, sql never listed."""
    path.write_text(json.dumps({
        "format": "jobby-tech-model/1", "name": "test-model", "labels": ["required", "nice", "other"],
        "t_req": 0.5, "t_nice": 0.5, "intercept": [0.0, 0.0, 0.0],
        "weights": {"tech=python": [4, 0, 0], "tech=django": [4, 0, 0], "tech=docker": [0, 4, 0], "tech=sql": [0, 0, 4]},
        "finder": {"terms": {"python": "python", "django": "django", "docker": "docker", "sql": "sql"}, "max_words": 1},
    }), encoding="utf-8")
    return path


def test_tech_model_predicts_required_and_nice(tmp_path):
    from jobby.determinator.tech_model import TechModel

    model = TechModel.load(_tech_model_file(tmp_path / "m.json"))
    pred = model.predict("Data Engineer", "Wymagania: Python, SQL. Mile widziane: Docker.")
    assert pred.required == ["python"]
    assert pred.nice == ["docker"]
    assert pred.p_required["python"] > 0.9 and pred.p_required["sql"] < 0.1


def test_tech_model_list_feeds_the_rules():
    facts = Facts(title="x", required_text=["python", "django"], nice_text=["docker"], text_model="m")
    decision = decide(facts, tags=TAGS, known=KNOWN, criteria=CRITERIA)
    assert decision.worth_it == "no" and decision.missing_required == ["django"]
    assert "(tech model)" in decision.reasoning


def _untyped_db(path: Path) -> None:
    """Two listings without board technology lists (like bulldog / olx)."""
    conn = duckdb.connect(str(path))
    conn.execute(
        """create table dim_job_listings (
            job_id varchar, job_board varchar, url varchar, company varchar, title varchar,
            city varchar, description varchar, technologies varchar[], seniority varchar,
            work_mode varchar, date_posted date, effective_from date, is_current boolean)"""
    )
    for job_id, text in (("ok", "Wymagania: Python. Praca w 100% zdalna."),
                         ("gap", "Wymagania: Python, Django. Praca w 100% zdalna.")):
        conn.execute(
            "insert into dim_job_listings values (?, 'bulldogjobs', ?, 'Co ' || ?, 'Junior Developer ' || ?, "
            "'Remote', ?, [], 'junior', 'remote', ?, ?, true)",
            [job_id, f"https://example.com/{job_id}", job_id, job_id, text, date(2026, 11, 15), date(2026, 11, 15)],
        )
    conn.close()


def _stub_chat(calls: list[str]):
    def fake_chat(base_url, model, *, system, prompt, **kwargs):
        calls.append(prompt)
        payload = {"work_mode": "remote", "min_years_experience": None, "required_languages": [],
                   "seniority": "junior", "role_summary": "Stub role."}
        if "required_technologies" in prompt:
            payload.update(required_technologies=["Python", "Django"], nice_to_have_technologies=[])
        return ChatResult(text=json.dumps(payload), wall_s=0.01, metrics={})
    return fake_chat


def test_runner_with_tech_model(tmp_path, monkeypatch):
    db = tmp_path / "source.duckdb"
    _untyped_db(db)
    tags_file = tmp_path / "resume_tags.yaml"
    tags_file.write_text("technologies: [Python, SQL]\n", encoding="utf-8")
    cfg = _test_config(tmp_path, db, tags_file, tech_extractor="logreg",
                       tech_model=_tech_model_file(tmp_path / "m.json"))
    monkeypatch.setattr(runner_mod, "resolve_ollama_url", lambda cfg: "http://stub")
    calls: list[str] = []
    summary = runner_mod.run(cfg, chat_fn=_stub_chat(calls), log=lambda _: None, text_only=True)

    assert summary["tech_extractor"] == "test-model"
    assert summary["counts"]["tech_model"] == 2
    assert summary["counts"]["rules_only"] == 1  # "gap": Django missing, no model call
    assert len(calls) == 1 and "required_technologies" not in calls[0]  # "ok": LLM only for the other facts
    with Store(cfg.storage.sqlite) as store:
        gap = store.result("gap")
        assert gap["eval_status"] == "rules_only" and gap["missing_required"] == ["django"]
        facts = Facts.from_dict(gap["extraction"]["facts"])
        assert facts.required_text == ["python", "django"] and facts.text_model == "test-model"
        assert store.result("ok")["worth_it"] == "yes"


def test_runner_falls_back_to_llm_without_model_file(tmp_path, monkeypatch):
    db = tmp_path / "source.duckdb"
    _untyped_db(db)
    tags_file = tmp_path / "resume_tags.yaml"
    tags_file.write_text("technologies: [Python, SQL]\n", encoding="utf-8")
    cfg = _test_config(tmp_path, db, tags_file, tech_extractor="logreg")  # model file does not exist
    monkeypatch.setattr(runner_mod, "resolve_ollama_url", lambda cfg: "http://stub")
    calls: list[str] = []
    logs: list[str] = []
    summary = runner_mod.run(cfg, chat_fn=_stub_chat(calls), log=logs.append)
    assert summary["tech_extractor"] == "llm"
    assert any("WARNING" in line and "tech model not found" in line for line in logs)
    assert len(calls) == 2 and all("required_technologies" in prompt for prompt in calls)
