"""Demo mode: the sample candidates in samples/ and the environment overrides."""

from __future__ import annotations

import dataclasses
import json

import pytest

from jobby.config import (
    ConfigError,
    StorageConfig,
    available_samples,
    load_config,
    load_criteria,
    ollama_candidates,
)
from jobby.determinator import runner as runner_mod
from jobby.determinator.resume_tags import load as load_resume_tags
from jobby.ollama_client import ChatResult
from jobby.resume import resume_text

SAMPLES = ["it-support", "java-fullstack", "python-backend"]


def test_samples_are_discovered():
    cfg = load_config()
    assert available_samples(cfg.project_dir) == SAMPLES


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_config_is_isolated(name):
    cfg = load_config(sample=name)
    folder = cfg.project_dir / "samples" / name
    assert cfg.source.mode == "fixture"
    assert cfg.source.path == cfg.project_dir / "fixtures" / "sample.duckdb"
    assert cfg.resume.source_path == folder / "resume.docx"
    assert cfg.resume.tags == folder / "resume_tags.yaml"
    assert cfg.resume.criteria == folder / "criteria.yaml"
    demo = cfg.project_dir / "data" / "demo" / name
    assert cfg.storage.sqlite.parent == demo
    assert cfg.paths.resumes_dir.parent == demo
    load_criteria(cfg)  # the sample's criteria file is valid


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_tags_are_in_the_resume(name):
    """A sample may only claim technologies its resume actually mentions."""
    cfg = load_config(sample=name)
    text = resume_text(cfg.resume.source_path).lower()
    missing = [tech for tech in load_resume_tags(cfg.resume.tags) if tech.lower() not in text]
    assert missing == []


def test_sample_from_environment(monkeypatch):
    monkeypatch.setenv("JOBBY_SAMPLE", "it-support")
    assert load_config().resume.source_path.parent.name == "it-support"


def test_unknown_sample_lists_the_available_ones():
    with pytest.raises(ConfigError, match="java-fullstack"):
        load_config(sample="nobody")


def test_api_environment_overrides(monkeypatch):
    monkeypatch.setenv("JOBBY_API_HOST", "0.0.0.0")
    monkeypatch.setenv("JOBBY_OPEN_BROWSER", "0")
    cfg = load_config()
    assert cfg.api.host == "0.0.0.0"
    assert cfg.api.open_browser is False


def test_ollama_url_accepts_a_list(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://ollama:11434, host.docker.internal:11434")
    cfg = load_config()
    cfg = dataclasses.replace(cfg, ollama=dataclasses.replace(cfg.ollama, url="auto"))
    assert ollama_candidates(cfg)[:2] == ["http://ollama:11434", "http://host.docker.internal:11434"]


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_runs_end_to_end(name, tmp_path, monkeypatch):
    """Every sample evaluates the demo listings with a stubbed model."""
    cfg = load_config(sample=name)
    cfg = dataclasses.replace(cfg, storage=StorageConfig(sqlite=tmp_path / "jobby.sqlite3"))
    monkeypatch.setattr(runner_mod, "resolve_ollama_url", lambda cfg: "http://stub")

    def fake_chat(base_url, model, *, system, prompt, **kwargs):
        payload = {"work_mode": None, "min_years_experience": None, "required_languages": [],
                   "seniority": None, "role_summary": "Stub role."}
        if "required_technologies" in prompt:
            payload.update(required_technologies=[], nice_to_have_technologies=[])
        return ChatResult(text=json.dumps(payload), wall_s=0.01, metrics={})

    summary = runner_mod.run(cfg, chat_fn=fake_chat, log=lambda _: None)
    counts = summary["counts"]
    assert counts["failed"] == 0
    assert counts["yes"] >= 1
    assert counts["yes"] + counts["no"] + counts["rules_only"] >= 3
