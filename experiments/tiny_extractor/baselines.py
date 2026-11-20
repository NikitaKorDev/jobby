"""Cheap methods: three rules and the "ultra tiny" linear model.

  all-mentioned   every technology the description mentions is required
  section-rules   required when in a requirements section or the title,
                  nice when in a nice-to-have section or "X is a plus"
  salience-top-k  the k most salient mentions (title, count, position) are
                  required; k tuned on dev (boards list ~5-7)
  logreg          logistic regression over hand-made features + context words

Also writes the candidate cache the encoder uses.

python -m experiments.tiny_extractor.baselines
"""

from __future__ import annotations

import json
import math
import pickle
import time

import numpy as np
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression

from .common import OUT, Finder, read_jsonl, write_jsonl
from .features import candidates, lr_features
from .metrics import evaluate, known_technologies, max_missing_required, prf, required_f1

PREDS = OUT / "preds"


def by_split() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"train": [], "dev": [], "test": []}
    for x in read_jsonl(OUT / "labeled.jsonl"):
        out[x["split"]].append(x)
    return out


def group(cands: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for c in cands:
        out.setdefault(c["job_id"], []).append(c)
    return out


def from_probs(cands: list[dict], probs: np.ndarray, t_req: float, t_nice: float) -> dict[str, dict]:
    """probs columns: required, nice, other."""
    preds: dict[str, dict] = {}
    for c, p in zip(cands, probs):
        row = preds.setdefault(c["job_id"], {"required": [], "nice": []})
        if p[0] >= t_req:
            row["required"].append(c["tech"])
        elif p[1] >= t_nice:
            row["nice"].append(c["tech"])
    return preds


def tune(cands: list[dict], probs: np.ndarray, listings: list[dict]) -> tuple[float, float]:
    """Thresholds on dev: t_req for required F1, then t_nice on listings with a nice list."""
    grid = [i / 100 for i in range(5, 96, 5)]
    t_req = max(grid, key=lambda t: required_f1(from_probs(cands, probs, t, 2.0), listings))
    nice_listings = [x for x in listings if x["nice"]]

    def nice_f1(t: float) -> float:
        preds = from_probs(cands, probs, t_req, t)
        tp = fp = fn = 0
        for x in nice_listings:
            truth, pred = set(x["nice"]), set((preds.get(x["job_id"]) or {}).get("nice") or [])
            tp += len(truth & pred); fp += len(pred - truth); fn += len(truth - pred)
        return prf(tp, fp, fn)[2]

    t_nice = max(grid, key=nice_f1) if nice_listings else 2.0
    return t_req, t_nice


def salience(c: dict) -> float:
    return 2.0 * c["in_title"] + math.log1p(c["n"]) - c["first_pos"] + (0.5 if "req" in c["kinds"] else 0.0)


def rule_preds(cands_by_job: dict[str, list[dict]], kind: str, k: int = 6) -> dict[str, dict]:
    preds: dict[str, dict] = {}
    for job_id, cs in cands_by_job.items():
        row = {"required": [], "nice": []}
        if kind == "all":
            row["required"] = [c["tech"] for c in cs]
        elif kind == "sections":
            for c in cs:
                if c["inline_nice"] or (c["first_kind"] == "nice" and not c["in_title"]):
                    row["nice"].append(c["tech"])
                elif c["in_title"] or "req" in c["kinds"]:
                    row["required"].append(c["tech"])
        elif kind == "topk":
            ranked = sorted(cs, key=salience, reverse=True)
            row["required"] = [c["tech"] for c in ranked[:k]]
        preds[job_id] = row
    return preds


def save_preds(name: str, preds: dict[str, dict], seconds_per_listing: float | None = None) -> None:
    rows = [{"job_id": job_id, **row, "seconds": seconds_per_listing} for job_id, row in preds.items()]
    write_jsonl(PREDS / f"{name}.jsonl", rows)


def main() -> None:
    known, max_missing = known_technologies(), max_missing_required()
    splits = by_split()
    t0 = time.perf_counter()
    cands = {name: [c for x in xs for c in candidates(x)] for name, xs in splits.items()}
    print(f"candidates built in {time.perf_counter() - t0:.0f}s: " + ", ".join(f"{k}={len(v)}" for k, v in cands.items()))
    for name, cs in cands.items():  # cache for the encoder
        write_jsonl(OUT / f"cands_{name}.jsonl", ({**c, "kinds": dict(c["kinds"])} for c in cs))

    results = {}
    dev_by, test_by = group(cands["dev"]), group(cands["test"])

    # -- rules --------------------------------------------------------------------
    best_k = max(range(1, 16), key=lambda k: required_f1(rule_preds(dev_by, "topk", k), splits["dev"]))
    for name, kind in (("rule-all-mentioned", "all"), ("rule-sections", "sections"), (f"rule-salience-top{best_k}", "topk")):
        preds = rule_preds(test_by, kind, best_k)
        save_preds(name, preds)
        results[name] = evaluate(preds, splits["test"], known=known, max_missing=max_missing)
        print(name, results[name])

    # -- logistic regression --------------------------------------------------------
    labels = ["required", "nice", "other"]
    vec = DictVectorizer()
    x_train = vec.fit_transform(lr_features(c) for c in cands["train"])
    y_train = np.array([labels.index(c["label"]) for c in cands["train"]])
    x_dev = vec.transform(lr_features(c) for c in cands["dev"])
    best = None
    for c_reg in (0.1, 0.3, 1.0):
        t1 = time.perf_counter()
        model = LogisticRegression(C=c_reg, max_iter=3000)
        model.fit(x_train, y_train)
        probs_dev = model.predict_proba(x_dev)
        t_req, t_nice = tune(cands["dev"], probs_dev, splits["dev"])
        f1 = required_f1(from_probs(cands["dev"], probs_dev, t_req, t_nice), splits["dev"])
        print(f"logreg C={c_reg}: dev req F1 {f1:.3f} (t_req={t_req}, t_nice={t_nice}, fit {time.perf_counter() - t1:.0f}s)")
        if best is None or f1 > best[0]:
            best = (f1, c_reg, model, t_req, t_nice)
    _, c_reg, model, t_req, t_nice = best
    blob = pickle.dumps({"vec": vec, "model": model, "t_req": t_req, "t_nice": t_nice})
    (OUT / "logreg.pkl").write_bytes(blob)

    # End-to-end timing on the test listings: find mentions, build features, predict.
    finder_raw = json.loads((OUT / "finder.json").read_text())
    finder = Finder(terms=finder_raw["terms"], max_words=finder_raw["max_words"])
    t2 = time.perf_counter()
    preds: dict[str, dict] = {}
    for x in splits["test"]:
        live = {**x, "mentions": finder.mentions(x["description"])}
        cs = candidates(live)
        if cs:
            probs = model.predict_proba(vec.transform(lr_features(c) for c in cs))
            preds.update(from_probs(cs, probs, t_req, t_nice))
        preds.setdefault(x["job_id"], {"required": [], "nice": []})
    per_listing = (time.perf_counter() - t2) / len(splits["test"])
    save_preds("logreg", preds, round(per_listing, 4))
    results["logreg"] = evaluate(preds, splits["test"], known=known, max_missing=max_missing)
    results["logreg"].update(seconds_per_listing=round(per_listing, 4), model_bytes=len(blob),
                             features=len(vec.vocabulary_), C=c_reg, t_req=t_req, t_nice=t_nice)
    print("logreg", results["logreg"])

    # Strongest weights, for the report.
    names = np.array(vec.get_feature_names_out())
    w = model.coef_[0] - model.coef_[2]  # required vs other
    top = {"toward_required": names[np.argsort(-w)[:25]].tolist(), "toward_other": names[np.argsort(w)[:25]].tolist()}
    (OUT / "logreg_weights.json").write_text(json.dumps(top, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "results_baselines.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
