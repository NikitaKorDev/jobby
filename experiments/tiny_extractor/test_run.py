"""Sandboxed determinator test run with the tech model. The real data is never written.

  prepare   copy data/jobby.sqlite3 -> data/test-run/jobby.sqlite3 (SQLite backup
            API), write data/test-run/jobby.yaml pointing only at the copy, record
            the LLM verdicts of listings without board lists and clear them in the
            COPY so the run re-evaluates them with the tech model
  compare   old (LLM technologies) vs new (tech model) verdicts, from the copy

python -m experiments.tiny_extractor.test_run prepare
python -m jobby --config data/test-run/jobby.yaml run --text-only
python -m experiments.tiny_extractor.test_run compare
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from collections import Counter

import yaml

from jobby.config import load_config
from jobby.data.store import EVAL_OK, Store
from jobby.determinator.decide import Facts

from .common import ROOT

SANDBOX = ROOT / "data" / "test-run"
REAL_DB = ROOT / "data" / "jobby.sqlite3"


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare() -> None:
    if SANDBOX.exists() and any(SANDBOX.iterdir()):
        sys.exit(f"{SANDBOX} already exists; remove it to start a fresh test run")
    SANDBOX.mkdir(parents=True)
    copy = SANDBOX / "jobby.sqlite3"
    src = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    src.backup(dst)
    dst.close(); src.close()

    # Config: the real settings, every path absolute, storage and outputs in the sandbox.
    real = load_config()
    raw = yaml.safe_load(real.config_path.read_text(encoding="utf-8"))
    raw["source"]["path"] = str(real.source.path)
    raw["storage"]["sqlite"] = str(copy)
    raw["resume"].update(source_path=str(real.resume.source_path), criteria=str(real.resume.criteria),
                         tag_aliases=str(real.resume.tag_aliases), tags=str(real.resume.tags))
    raw["determinator"]["tech_model"] = str(real.determinator.tech_model)
    raw["paths"] = {"resumes_dir": str(SANDBOX / "resumes"), "bench_dir": str(SANDBOX / "bench")}
    raw.setdefault("api", {})["open_browser"] = False
    (SANDBOX / "jobby.yaml").write_text(
        "# Sandbox config for the tech-model test run: storage is a COPY of data/jobby.sqlite3.\n"
        + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    # LLM-evaluated listings without board lists, not touched by the user (status "processed").
    before = []
    with Store(copy) as store:
        for row in store.results_with_status():
            facts = Facts.from_dict(((row.get("extraction") or {}).get("facts")) or {})
            if row.get("eval_status") == EVAL_OK and facts.required_board is None and facts.model:
                before.append({
                    "job_id": row["job_id"], "board": row.get("board"), "title": row.get("title"),
                    "worth_it": row.get("worth_it"), "chance": row.get("chance"),
                    "missing_required": row.get("missing_required"), "reasoning": row.get("reasoning"),
                    "llm_required": (facts.model or {}).get("required_technologies"),
                })
        store.clear_results([b["job_id"] for b in before])
    (SANDBOX / "before.json").write_text(json.dumps(before, ensure_ascii=False, indent=1), encoding="utf-8")
    (SANDBOX / "real_db.sha256").write_text(sha256(REAL_DB), encoding="utf-8")
    print(f"sandbox ready: {SANDBOX}")
    print(f"  {len(before)} LLM-evaluated listings without board lists cleared in the copy for re-evaluation")
    print(f"  real database fingerprint saved ({REAL_DB.name})")


def compare() -> None:
    before = {b["job_id"]: b for b in json.loads((SANDBOX / "before.json").read_text())}
    with Store(SANDBOX / "jobby.sqlite3") as store:
        after = {job_id: store.result(job_id) for job_id in before}
        new_rows = [r for r in store.results_with_status()
                    if r["job_id"] not in before
                    and ((r.get("extraction") or {}).get("facts") or {}).get("text_model")]
        meta = store.meta_json("last_run")
    flips = Counter()
    lines = []
    for job_id, b in before.items():
        a = after.get(job_id)
        if not a:
            flips["not re-evaluated"] += 1
            continue
        flips[f"{b['worth_it']} -> {a['worth_it']}"] += 1
        if b["worth_it"] != a["worth_it"]:
            facts = (a.get("extraction") or {}).get("facts") or {}
            lines.append(
                f"- {b['board']} · {b['title'][:60]}: {b['worth_it']} -> {a['worth_it']}\n"
                f"    LLM required:        {', '.join(b['llm_required'] or []) or '-'}  (missing: {', '.join(b['missing_required'] or []) or '-'})\n"
                f"    tech model required: {', '.join(facts.get('required_text') or []) or '-'}  (missing: {', '.join(a['missing_required'] or []) or '-'})"
            )
    real_ok = sha256(REAL_DB) == (SANDBOX / "real_db.sha256").read_text().strip()
    print(f"real data/jobby.sqlite3 unchanged: {real_ok}")
    print(f"last run: {json.dumps({k: meta.get(k) for k in ('tech_extractor', 'todo', 'counts', 'model_seconds_mean', 'wall_s')})}")
    print(f"re-evaluated listings ({len(before)}): {dict(flips)}")
    print(f"new listings evaluated with the tech model: {len(new_rows)} "
          f"({Counter(r['worth_it'] for r in new_rows)})")
    print("\nverdicts that changed:")
    print("\n".join(lines) or "  none")


if __name__ == "__main__":
    {"prepare": prepare, "compare": compare}[sys.argv[1]]()
