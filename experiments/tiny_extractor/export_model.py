"""Export the trained logistic regression as jobby's tech model (plain JSON).

Checks before writing:
  1. pure-Python scoring == scikit-learn predict_proba on 5000 candidates
  2. jobby.determinator.tech_model reproduces the experiment's test
     predictions (preds/logreg.jsonl) on every test listing

python -m experiments.tiny_extractor.export_model [--out models/tech_extractor.json]
"""

from __future__ import annotations

import argparse
import itertools
import json
import pickle
from datetime import date

import numpy as np

from jobby.determinator.tech_model import FORMAT, LABELS, Finder, TechModel, lr_features

from .common import OUT, ROOT, read_jsonl


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "models" / "tech_extractor.json"))
    args = ap.parse_args()

    lr = pickle.loads((OUT / "logreg.pkl").read_bytes())
    vec, model = lr["vec"], lr["model"]
    assert list(model.classes_) == [0, 1, 2], model.classes_
    finder = json.loads((OUT / "finder.json").read_text())
    names = vec.get_feature_names_out()
    coef = model.coef_  # (3, n_features), class order = LABELS
    weights = {str(name): [float(coef[k, i]) for k in range(3)] for i, name in enumerate(names) if np.any(coef[:, i])}
    blob = {
        "format": FORMAT,
        "name": f"logreg-{date.today().isoformat()}",
        "labels": list(LABELS),
        "trained_on": "justjoin + nofluff board lists, experiment/tiny_extractor",
        "t_req": lr["t_req"],
        "t_nice": lr["t_nice"],
        "intercept": [float(v) for v in model.intercept_],
        "weights": weights,
        "finder": {"terms": finder["terms"], "max_words": finder["max_words"]},
    }
    tmp = OUT / "tech_extractor.candidate.json"
    tmp.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    tm = TechModel.load(tmp)

    # 1. scoring equivalence
    cands = list(itertools.islice(read_jsonl(OUT / "cands_test.jsonl"), 5000))
    sk = model.predict_proba(vec.transform(lr_features(c) for c in cands))
    ours = np.array([tm.proba(lr_features(c)) for c in cands])
    diff = float(np.abs(sk - ours).max())
    print(f"max |p_sklearn - p_jobby| over {len(cands)} candidates: {diff:.2e}")
    assert diff < 1e-9, diff

    # 2. end-to-end equivalence with the experiment's test predictions
    expected = {r["job_id"]: r for r in read_jsonl(OUT / "preds" / "logreg.jsonl")}
    test = [x for x in read_jsonl(OUT / "labeled.jsonl") if x["split"] == "test"]
    mismatches = 0
    for x in test:
        got = tm.predict(x["title"], x["description"])
        want = expected[x["job_id"]]
        if set(got.required) != set(want["required"]) or set(got.nice) != set(want["nice"]):
            mismatches += 1
    print(f"test listings: {len(test)}, prediction mismatches vs experiment: {mismatches}")
    assert mismatches == 0

    from pathlib import Path

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(out)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {len(weights)} weights, {len(finder['terms'])} vocabulary phrases)")


if __name__ == "__main__":
    main()
