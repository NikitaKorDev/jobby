"""Per-candidate probabilities, so thresholds can be re-tuned without re-running models.

Two tunings per probabilistic method:
  F1-tuned        threshold that best reproduces the board's required list
  verdict-tuned   threshold that best reproduces the rule's verdict (balanced
                  accuracy of "more than max_missing_required missing")
"""

from __future__ import annotations

import pickle

import numpy as np

from .common import OUT, read_jsonl, write_jsonl
from .features import lr_features
from .metrics import evaluate

PROBS = OUT / "probs"


def dump(name: str, split: str, cands: list[dict], probs: np.ndarray) -> None:
    write_jsonl(PROBS / f"{name}_{split}.jsonl",
                ({"job_id": c["job_id"], "tech": c["tech"], "p": [round(float(v), 4) for v in p]} for c, p in zip(cands, probs)))


def load(name: str, split: str) -> list[dict]:
    return list(read_jsonl(PROBS / f"{name}_{split}.jsonl"))


def preds_at(rows: list[dict], t_req: float, t_nice: float = 2.0) -> dict[str, dict]:
    preds: dict[str, dict] = {}
    for r in rows:
        row = preds.setdefault(r["job_id"], {"required": [], "nice": []})
        if r["p"][0] >= t_req:
            row["required"].append(r["tech"])
        elif r["p"][1] >= t_nice:
            row["nice"].append(r["tech"])
    return preds


def verdict_tuned(name: str, dev: list[dict], *, known: set[str], max_missing: int) -> float:
    rows = load(name, "dev")
    grid = [i / 100 for i in range(2, 96, 2)]
    return max(grid, key=lambda t: evaluate(preds_at(rows, t), dev, known=known, max_missing=max_missing)["decision_balanced_acc"])


def dump_logreg() -> None:
    lr = pickle.loads((OUT / "logreg.pkl").read_bytes())
    for split in ("dev", "test"):
        cands = list(read_jsonl(OUT / f"cands_{split}.jsonl"))
        probs = lr["model"].predict_proba(lr["vec"].transform(lr_features(c) for c in cands))
        dump("logreg", split, cands, probs)


if __name__ == "__main__":
    dump_logreg()
    print("logreg probabilities written")
