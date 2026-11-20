"""Step 1: build the dataset from the scraper database.

  labeled  justjoin + nofluff listings whose board lists required / nice
           technologies separately (labels for free), split by company
  target   listings the determinator really needs this for (bulldog, olx,
           nofluff without lists), with qwen3.5:2b's stored extraction when
           jobby already evaluated them

python -m experiments.tiny_extractor.build_dataset
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
from collections import Counter

import duckdb

from jobby.determinator.resume_tags import load as load_resume_tags

from .common import DUCKDB, OUT, ROOT, Finder, canon, split_for, tags, write_jsonl

MIN_DESC = 300
EVAL_SMALL = 150  # test listings also run through the slow models (qwen, GLiNER)


def main() -> None:
    t = tags()
    con = duckdb.connect(str(DUCKDB), read_only=True)
    rows = con.execute(
        """select job_id, job_board, company, title, description, technologies,
                  technologies_required, technologies_nice
           from dim_job_listings where is_current"""
    ).fetchall()
    con.close()
    print(f"{len(rows)} current listings")

    known_path = ROOT / "config" / "resume_tags.yaml"
    known = load_resume_tags(known_path) if known_path.is_file() else []
    finder = Finder.build((r[5] or [] for r in rows), t, extra=known)
    print(f"finder: {len(finder.terms)} phrases, up to {finder.max_words} words")

    # qwen3.5:2b extractions jobby already stored (only for listings without board lists)
    qwen: dict[str, dict] = {}
    sqlite_path = ROOT / "data" / "jobby.sqlite3"
    if sqlite_path.is_file():
        db = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        for job_id, ext, model in db.execute("select job_id, extraction, model from listing_results where extraction is not null"):
            m = (json.loads(ext).get("facts") or {}).get("model") or {}
            if isinstance(m.get("required_technologies"), list):
                qwen[job_id] = {
                    "model": model,
                    "required": canon(m["required_technologies"], t),
                    "nice": canon(m.get("nice_to_have_technologies") or [], t),
                }
        db.close()

    labeled, target, seen = [], [], set()
    dropped = Counter()
    for job_id, board, company, title, desc, techs, req, nice in rows:
        desc = (desc or "").strip()
        if len(desc) < MIN_DESC:
            dropped["short description"] += 1
            continue
        digest = hashlib.md5(re.sub(r"\s+", " ", desc.lower())[:4000].encode()).hexdigest()
        if digest in seen:
            dropped["duplicate description"] += 1
            continue
        seen.add(digest)
        item = {
            "job_id": job_id, "board": board, "company": company, "title": title,
            "description": desc, "mentions": finder.mentions(desc),
        }
        if board in {"justjoin", "nofluff"} and req is not None:
            item.update(split=split_for(company), required=canon(req, t), nice=canon(nice, t))
            labeled.append(item)
        else:
            item.update(split="target", required=None, nice=None, qwen=qwen.get(job_id))
            target.append(item)

    # Prune the vocabulary on TRAIN statistics only: a term mentioned in 30+
    # train listings that the boards almost never list as required/nice is a
    # common word there ("development", "b2b", Polish "jest" = "is").
    seen_n, listed_n = Counter(), Counter()
    for x in labeled:
        if x["split"] != "train":
            continue
        listed = set(x["required"]) | set(x["nice"])
        for name in {m[0] for m in x["mentions"]}:
            seen_n[name] += 1
            listed_n[name] += name in listed
    drop = {name for name, n in seen_n.items() if n >= 30 and listed_n[name] / n < 0.02}
    finder = finder.without(drop)
    for x in labeled + target:
        x["mentions"] = finder.mentions(x["description"])
    print(f"pruned {len(drop)} common-word terms; finder now {len(finder.terms)} phrases")

    random.seed(7)
    test_ids = [x["job_id"] for x in labeled if x["split"] == "test"]
    eval_small = sorted(random.sample(test_ids, min(EVAL_SMALL, len(test_ids))))

    write_jsonl(OUT / "labeled.jsonl", labeled)
    write_jsonl(OUT / "target.jsonl", target)
    (OUT / "eval_small_ids.json").write_text(json.dumps(eval_small), encoding="utf-8")
    (OUT / "finder.json").write_text(json.dumps({"terms": finder.terms, "max_words": finder.max_words}), encoding="utf-8")

    # -- stats ------------------------------------------------------------------
    stats: dict = {"dropped": dict(dropped), "splits": {}, "target": {}}
    for split in ("train", "dev", "test"):
        part = [x for x in labeled if x["split"] == split]
        req_total = req_found = nice_total = nice_found = 0
        labels = Counter()
        for x in part:
            found = {name for name, _, _ in x["mentions"]}
            req_total += len(x["required"]); req_found += len(set(x["required"]) & found)
            nice_total += len(x["nice"]); nice_found += len(set(x["nice"]) & found)
            for name in found:
                labels["required" if name in x["required"] else "nice" if name in x["nice"] else "other"] += 1
        stats["splits"][split] = {
            "listings": len(part),
            "boards": dict(Counter(x["board"] for x in part)),
            "companies": len({x["company"] for x in part}),
            "mentions_per_listing": round(sum(len(x["mentions"]) for x in part) / max(1, len(part)), 1),
            "required_found_in_text": round(req_found / max(1, req_total), 3),
            "nice_found_in_text": round(nice_found / max(1, nice_total), 3),
            "distinct_tech_labels": dict(labels),
        }
    stats["target"] = {
        "listings": len(target),
        "boards": dict(Counter(x["board"] for x in target)),
        "with_qwen_extraction": sum(1 for x in target if x["qwen"]),
    }
    stats["eval_small"] = len(eval_small)
    stats["pruned_terms"] = sorted(drop)
    (OUT / "dataset_stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
