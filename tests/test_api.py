from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from conftest import seed_result
from jobby.api.app import DOCX_MEDIA_TYPE, LAST_RUN_META_KEY, create_app
from jobby.data.store import APPLIED, FAILED, GENERATING, PROCESSED, QUEUED, READY, REJECTED

URL_ID = "justjoin:https://justjoin.it/job-offer/acme-python-dev-warszawa-python"


def enc(job_id: str) -> str:
    """What the frontend sends: encodeURIComponent(job_id)."""
    return quote(job_id, safe="")


class FakeCheck:
    def __init__(self, verdict: str = "online", detail: str = "the page is up") -> None:
        self.verdict, self.detail, self.calls = verdict, detail, []

    def __call__(self, url: str):
        self.calls.append(url)
        return self.verdict, self.detail


@pytest.fixture
def check():
    return FakeCheck()


@pytest.fixture
def app(cfg, store, check):
    return create_app(cfg, store, start_worker=False, online_check=check, tailor_fn=lambda job: None, dist_dir=cfg.project_dir / "no-dist")


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def _make_ready(store, cfg, job_id: str) -> Path:
    store.queue_resume(job_id=job_id, company="Acme", title="Dev", url="https://example.com/x")
    store.claim_next_resume()
    path = cfg.paths.resumes_dir / f"Acme - Dev - {job_id[-6:]}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"PK fake docx")
    store.finish_resume(job_id, str(path))
    return path


# -- stats ---------------------------------------------------------------------------

def test_stats(client, store):
    seed_result(store, "a")
    seed_result(store, "b", worth_it="no", chance=10)
    body = client.get("/api/stats").json()
    assert body["counts"]["worth_it_yes"] == 1 and body["counts"]["worth_it_no"] == 1
    assert body["counts"][PROCESSED] == 2
    assert body["last_run"] is None
    store.meta_set(LAST_RUN_META_KEY, json.dumps({"finished_at": "2026-11-18T10:00:00+00:00", "processed": 5}))
    assert client.get("/api/stats").json()["last_run"]["processed"] == 5


# -- listings --------------------------------------------------------------------------------

def test_listings_sorted_filtered_paginated(client, store):
    seed_result(store, "low", chance=40)
    seed_result(store, "high", chance=90)
    seed_result(store, "mid", chance=60)
    seed_result(store, "no", worth_it="no", chance=99)
    seed_result(store, "queued", chance=95)
    store.queue_resume(job_id="queued", company="Acme", title="t", url=None)

    body = client.get("/api/listings").json()
    assert [item["job_id"] for item in body["items"]] == ["high", "mid", "low"]
    assert body["total"] == 3
    item = body["items"][0]
    assert set(item) == {
        "job_id", "title", "company", "board", "url", "city", "work_mode", "seniority",
        "chance", "reasoning", "role_summary", "missing_required", "processed_at", "date_posted", "origin",
    }
    assert item["missing_required"] == [] and item["city"] == "Warszawa" and item["chance"] == 90
    assert item["origin"] == "polish"

    page = client.get("/api/listings?limit=1&offset=1").json()
    assert [item["job_id"] for item in page["items"]] == ["mid"] and page["total"] == 3


def _seed_mixed(store):
    seed_result(store, "jj", chance=60, board="justjoin", date_posted="2026-11-20")
    seed_result(store, "hl", chance=80, board="himalayas", city=None, title="Backend Engineer",
                company="Globex", date_posted="2026-11-22", seniority="mid")
    seed_result(store, "wf", chance=50, board="wellfound", work_mode=None, seniority="junior, mid",
                company="Initech", role_summary="Kubernetes platform work", date_posted=None)
    seed_result(store, "nf", chance=70, board="nofluff", work_mode="hybrid", seniority=None,
                date_posted="2026-11-23")
    seed_result(store, "gone", chance=99, board="himalayas", worth_it="no")


def _ids(client, query: str) -> list[str]:
    body = client.get(f"/api/listings?{query}").json()
    assert body["total"] == len(body["items"])
    return [item["job_id"] for item in body["items"]]


def test_listings_filter_by_origin(client, store):
    _seed_mixed(store)
    assert _ids(client, "origin=foreign") == ["hl", "wf"]
    assert _ids(client, "origin=polish") == ["nf", "jj"]
    items = client.get("/api/listings?origin=foreign").json()["items"]
    assert {item["origin"] for item in items} == {"foreign"}


def test_listings_filters_combine(client, store):
    _seed_mixed(store)
    assert _ids(client, "board=himalayas&board=nofluff") == ["hl", "nf"]
    assert _ids(client, "work_mode=hybrid") == ["nf"]
    assert _ids(client, "work_mode=unknown") == ["wf"]
    assert _ids(client, "seniority=mid") == ["hl", "wf"]  # "junior, mid" matches mid
    assert _ids(client, "seniority=unknown") == ["nf"]
    assert _ids(client, "q=globex") == ["hl"]
    assert _ids(client, "q=KUBERNETES") == ["wf"]  # role summary, any case
    assert _ids(client, "q=100%25") == []  # % is literal, not a wildcard
    assert _ids(client, "min_chance=65") == ["hl", "nf"]
    assert _ids(client, "origin=foreign&seniority=junior") == ["wf"]


def test_listings_sort_newest(client, store):
    _seed_mixed(store)
    # newest posting first, undated last
    assert _ids(client, "sort=newest") == ["nf", "hl", "jj", "wf"]
    assert client.get("/api/listings?sort=oldest").status_code == 422
    assert client.get("/api/listings?origin=mars").status_code == 422


def test_listing_facets(client, store):
    _seed_mixed(store)
    body = client.get("/api/listings/facets").json()
    assert body["total"] == 4
    assert body["origin"] == {"foreign": 2, "polish": 2}
    assert {(b["board"], b["origin"], b["count"]) for b in body["boards"]} == {
        ("himalayas", "foreign", 1), ("wellfound", "foreign", 1),
        ("justjoin", "polish", 1), ("nofluff", "polish", 1),
    }
    assert body["work_modes"] == {"remote": 2, "hybrid": 1, "unknown": 1}
    assert body["seniority"] == {"junior": 2, "mid": 2, "unknown": 1}


def test_listings_rejects_bad_paging(client):
    response = client.get("/api/listings?limit=0")
    assert response.status_code == 422 and isinstance(response.json()["detail"], str)


# -- reject ------------------------------------------------------------------------------------

def test_reject_keeps_only_key_and_deletes_resume_file(client, store, cfg):
    seed_result(store, URL_ID)
    path = _make_ready(store, cfg, URL_ID)
    response = client.post(f"/api/listings/{enc(URL_ID)}/reject")
    assert response.json() == {"ok": True}
    assert store.state(URL_ID) == REJECTED
    assert store.result(URL_ID) is None and store.resume(URL_ID) is None
    assert not path.exists()


def test_reject_unknown_is_404(client):
    response = client.post("/api/listings/nope/reject")
    assert response.status_code == 404 and isinstance(response.json()["detail"], str)


# -- apply -------------------------------------------------------------------------------------------

def test_apply_online_queues(client, store, check, app):
    seed_result(store, URL_ID)
    response = client.post(f"/api/listings/{enc(URL_ID)}/apply", json={"force": False})
    assert response.status_code == 200
    assert response.json()["result"] == "queued"
    assert check.calls == ["https://justjoin.it/job-offer/" + URL_ID]
    assert store.state(URL_ID) == QUEUED
    row = store.resume(URL_ID)
    assert row["company"] == "Acme" and row["url"] == check.calls[0]
    assert app.state.worker._wake.is_set()


def test_apply_without_body(client, store):
    seed_result(store, "a")
    assert client.post("/api/listings/a/apply").json()["result"] == "queued"


def test_apply_gone_removes_listing(client, store, check):
    seed_result(store, "a")
    check.verdict, check.detail = "gone", "the page answers HTTP 404"
    body = client.post("/api/listings/a/apply", json={}).json()
    assert body["result"] == "gone" and "404" in body["detail"]
    assert store.state("a") == REJECTED and store.result("a") is None and store.resume("a") is None


def test_apply_inconclusive_queues_nothing_until_forced(client, store, check):
    seed_result(store, "a")
    check.verdict, check.detail = "inconclusive", "the site blocked the check (HTTP 403)"
    body = client.post("/api/listings/a/apply", json={"force": False}).json()
    assert body["result"] == "inconclusive" and "403" in body["detail"]
    assert store.state("a") == PROCESSED and store.resume("a") is None

    body = client.post("/api/listings/a/apply", json={"force": True}).json()
    assert body["result"] == "queued"
    assert store.state("a") == QUEUED
    assert len(check.calls) == 1  # force skips the slow check


def test_apply_only_from_processed(client, store):
    seed_result(store, "a")
    store.queue_resume(job_id="a", company="Acme", title="t", url=None)
    response = client.post("/api/listings/a/apply", json={})
    assert response.status_code == 409 and "queued" in response.json()["detail"]
    store.reject("a")
    assert client.post("/api/listings/a/apply", json={}).status_code == 409
    assert client.post("/api/listings/unknown/apply", json={}).status_code == 404


# -- queue + retry + file ------------------------------------------------------------------------------

def test_queue_items(client, store, cfg):
    seed_result(store, "ready")
    seed_result(store, "queued")
    seed_result(store, "failed")
    path = _make_ready(store, cfg, "ready")
    store.queue_resume(job_id="failed", company="Beta", title="QA", url="https://example.com/f")
    store.claim_next_resume()
    store.fail_resume("failed", "RuntimeError: boom")
    store.queue_resume(job_id="queued", company="Gamma", title="Dev", url="https://example.com/q")

    items = {item["job_id"]: item for item in client.get("/api/queue").json()["items"]}
    assert set(items) == {"ready", "queued", "failed"}
    assert set(items["ready"]) == {"job_id", "status", "company", "title", "url", "file_name", "error", "attempts", "updated_at"}
    assert items["ready"]["status"] == READY and items["ready"]["file_name"] == path.name
    assert items["failed"]["status"] == FAILED and items["failed"]["error"] == "RuntimeError: boom"
    assert items["failed"]["attempts"] == 1
    assert items["queued"]["status"] == QUEUED and items["queued"]["file_name"] is None


def test_retry(client, store, app):
    seed_result(store, "a")
    store.queue_resume(job_id="a", company="Acme", title="t", url=None)
    assert client.post("/api/queue/a/retry").json() == {"ok": False}  # not failed
    store.claim_next_resume()
    store.fail_resume("a", "boom")
    app.state.worker._wake.clear()
    assert client.post("/api/queue/a/retry").json() == {"ok": True}
    assert store.resume("a")["status"] == QUEUED and app.state.worker._wake.is_set()


def test_resume_file_download(client, store, cfg):
    seed_result(store, URL_ID)
    path = _make_ready(store, cfg, URL_ID)
    response = client.get(f"/api/resumes/{enc(URL_ID)}/file")
    assert response.status_code == 200
    assert response.headers["content-type"] == DOCX_MEDIA_TYPE
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment") and path.name.replace(" ", "%20") in disposition
    assert response.content == b"PK fake docx"


def test_resume_file_missing(client, store, cfg):
    assert client.get("/api/resumes/none/file").status_code == 404
    seed_result(store, "a")
    path = _make_ready(store, cfg, "a")
    path.unlink()
    response = client.get("/api/resumes/a/file")
    assert response.status_code == 404 and "missing" in response.json()["detail"]


# -- applied + applications + outcome -----------------------------------------------------------------------

def test_applied_only_from_ready(client, store, cfg):
    seed_result(store, "a")
    assert client.post("/api/listings/a/applied").json() == {"ok": False}
    _make_ready(store, cfg, "a")
    assert client.post("/api/listings/a/applied").json() == {"ok": True}
    assert store.state("a") == APPLIED


def test_applied_leaves_the_queue(client, store, cfg):
    seed_result(store, "a")
    seed_result(store, "b")
    path = _make_ready(store, cfg, "a")
    _make_ready(store, cfg, "b")
    assert client.post("/api/listings/a/applied").json() == {"ok": True}
    assert [item["job_id"] for item in client.get("/api/queue").json()["items"]] == ["b"]
    # The resume stays downloadable from the Applications page.
    assert client.get("/api/applications").json()["items"][0]["file_name"] == path.name
    assert client.get("/api/resumes/a/file").status_code == 200


def test_applications_and_outcome(client, store, cfg):
    seed_result(store, URL_ID)
    path = _make_ready(store, cfg, URL_ID)
    client.post(f"/api/listings/{enc(URL_ID)}/applied")
    items = client.get("/api/applications").json()["items"]
    assert len(items) == 1
    item = items[0]
    assert set(item) == {"job_id", "company", "title", "url", "file_name", "applied_at", "outcome", "outcome_at"}
    assert item["job_id"] == URL_ID and item["file_name"] == path.name and item["outcome"] is None

    assert client.post(f"/api/applications/{enc(URL_ID)}/outcome", json={"outcome": "accepted"}).json() == {"ok": True}
    item = client.get("/api/applications").json()["items"][0]
    assert item["outcome"] == "accepted" and item["outcome_at"]

    assert client.post("/api/applications/unknown/outcome", json={"outcome": "rejected"}).json() == {"ok": False}
    bad = client.post(f"/api/applications/{enc(URL_ID)}/outcome", json={"outcome": "ghosted"})
    assert bad.status_code == 422 and isinstance(bad.json()["detail"], str) and "outcome" in bad.json()["detail"]


# -- app plumbing ---------------------------------------------------------------------------------------------

def test_unknown_api_route_is_json_404(client):
    response = client.get("/api/nothing-here")
    assert response.status_code == 404 and response.json() == {"detail": "no such API route: /api/nothing-here"}


def test_lifespan_recovers_stuck_resumes(cfg, store, check):
    seed_result(store, "a")
    store.queue_resume(job_id="a", company="Acme", title="t", url=None)
    store.claim_next_resume()
    assert store.state("a") == GENERATING
    app = create_app(cfg, store, start_worker=False, online_check=check, tailor_fn=lambda job: None)
    with TestClient(app):
        assert store.state("a") == QUEUED


def test_lifespan_starts_and_stops_worker(cfg, store, check, tmp_path):
    seed_result(store, "a")
    produced = tmp_path / "made.docx"

    def tailor(job):
        produced.write_bytes(b"docx")
        return produced

    app = create_app(cfg, store, start_worker=True, online_check=check, tailor_fn=tailor)
    with TestClient(app) as client:
        assert app.state.worker.alive
        assert client.post("/api/listings/a/apply", json={}).json()["result"] == "queued"
        import time

        deadline = time.time() + 5
        while store.state("a") != READY and time.time() < deadline:
            time.sleep(0.02)
        assert store.state("a") == READY
    assert not app.state.worker.alive


def test_spa_served_with_fallback(cfg, store, check, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(cfg, store, start_worker=False, online_check=check, tailor_fn=lambda job: None, dist_dir=dist)
    with TestClient(app) as client:
        assert "root" in client.get("/").text
        assert "root" in client.get("/queue").text  # client route -> index.html
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/queue/assets/app.js").text == "console.log(1)"
        assert client.get("/missing.js").status_code == 404
        assert client.get("/../config/jobby.yaml").status_code == 404
        assert client.get("/..%2Fconfig%2Fjobby.yaml").status_code == 404
        assert client.get("/assets/..%2F..%2Fconfig%2Fjobby.yaml").status_code == 404
        assert client.get("/api/stats").status_code == 200
        assert client.get("/api/nope").json()["detail"].startswith("no such API route")


def test_no_spa_when_dist_missing(client):
    assert client.get("/").status_code == 404
