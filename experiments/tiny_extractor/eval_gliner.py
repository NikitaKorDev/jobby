"""Zero-shot GLiNER2 (multilingual, 287M): extract "required technology" and
"nice-to-have technology" spans straight from the description, no training.

The confidence threshold is chosen on 40 dev listings, then applied to the
eval_small test listings.

python -m experiments.tiny_extractor.eval_gliner
"""

from __future__ import annotations

import json
import os
import random
import time

import torch
from gliner2 import AutoExtractor

from .baselines import save_preds
from .common import OUT, canon, read_jsonl, tags, write_jsonl
from .metrics import evaluate, known_technologies, max_missing_required, required_f1

MODEL = "fastino/gliner2.5-multi-v1"
TYPES = {
    "required technology": (
        "a programming language, framework, library, database, cloud platform or software tool "
        "that the candidate MUST know (requirements, must have, wymagania, oczekujemy)"
    ),
    "nice-to-have technology": (
        "a technology that is only a plus or preferred (nice to have, mile widziane, dodatkowym atutem)"
    ),
}


def run(model, listings: list[dict]) -> list[dict]:
    rows = []
    for i, x in enumerate(listings, 1):
        t0 = time.perf_counter()
        res = model.extract_entities_long(x["description"], TYPES, threshold=0.2, include_confidence=True)
        seconds = time.perf_counter() - t0
        ents = res.get("entities", res)
        rows.append({
            "job_id": x["job_id"], "seconds": round(seconds, 3),
            "spans": {kind: [(e["text"], round(float(e["confidence"]), 3)) for e in ents.get(kind, [])] for kind in TYPES},
        })
        if i % 10 == 0:
            print(f"{i}/{len(listings)} {seconds:.1f}s", flush=True)
    return rows


def to_preds(rows: list[dict], threshold: float) -> dict[str, dict]:
    t = tags()
    preds = {}
    for r in rows:
        req = canon([s for s, c in r["spans"]["required technology"] if c >= threshold], t)
        nice = [n for n in canon([s for s, c in r["spans"]["nice-to-have technology"] if c >= threshold], t) if n not in req]
        preds[r["job_id"]] = {"required": req, "nice": nice}
    return preds


def main() -> None:
    torch.set_num_threads(6)  # faster than 14 on this hybrid CPU
    labeled = list(read_jsonl(OUT / "labeled.jsonl"))
    eval_ids = set(json.loads((OUT / "eval_small_ids.json").read_text()))
    random.seed(11)
    dev = random.sample([x for x in labeled if x["split"] == "dev"], 40)
    test = [x for x in labeled if x["job_id"] in eval_ids]

    t0 = time.perf_counter()
    model = AutoExtractor.from_pretrained(MODEL)
    model.eval()
    print(f"loaded {MODEL} in {time.perf_counter() - t0:.0f}s", flush=True)
    with torch.inference_mode():
        dev_rows = run(model, dev)
        test_rows = run(model, test)
    write_jsonl(OUT / "gliner_raw.jsonl", dev_rows + test_rows)

    threshold = max((0.2, 0.3, 0.4, 0.5, 0.6, 0.7), key=lambda th: required_f1(to_preds(dev_rows, th), dev))
    preds = to_preds(test_rows, threshold)
    per_listing = sum(r["seconds"] for r in test_rows) / len(test_rows)
    save_preds("gliner2-multi-zeroshot", preds, round(per_listing, 3))
    res = evaluate(preds, test, known=known_technologies(), max_missing=max_missing_required())
    res.update(seconds_per_listing=round(per_listing, 3), threshold=threshold)
    print(res)
    (OUT / "results_gliner.json").write_text(json.dumps({"gliner2-multi-zeroshot": res}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
