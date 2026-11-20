"""Run the trained models on the listings jobby actually needs them for
(bulldog, olx, nofluff without lists: no board labels exist there) and
compare with the qwen3.5:2b extractions jobby already stored for some of them.

python -m experiments.tiny_extractor.target_compare
"""

from __future__ import annotations

import json
import pickle
import time

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from .baselines import from_probs
from .common import OUT, read_jsonl, write_jsonl
from .features import candidates, lr_features
from .train_encoder import predict


def main() -> None:
    target = list(read_jsonl(OUT / "target.jsonl"))
    out: dict[str, dict] = {}

    lr = pickle.loads((OUT / "logreg.pkl").read_bytes())
    enc_dir = OUT / "models" / "encoder-minilm-l6"
    enc_res = json.loads((OUT / "results_encoder-minilm-l6.json").read_text())["encoder-minilm-l6-fp32"]
    tok = AutoTokenizer.from_pretrained(enc_dir)
    enc = AutoModelForSequenceClassification.from_pretrained(enc_dir, dtype=torch.float32)
    torch.set_num_threads(6)

    for name in ("logreg", "encoder-minilm-l6-fp32"):
        preds: dict[str, dict] = {}
        t0 = time.perf_counter()
        for x in target:
            cs = candidates(x)
            if cs:
                if name == "logreg":
                    probs = lr["model"].predict_proba(lr["vec"].transform(lr_features(c) for c in cs))
                    preds.update(from_probs(cs, probs, lr["t_req"], lr["t_nice"]))
                else:
                    preds.update(from_probs(cs, predict(enc, tok, cs, 128, batch=64), enc_res["t_req"], enc_res["t_nice"]))
            preds.setdefault(x["job_id"], {"required": [], "nice": []})
        print(f"{name}: {len(target)} target listings in {time.perf_counter() - t0:.0f}s", flush=True)
        write_jsonl(OUT / "preds" / f"target-{name}.jsonl", ({"job_id": k, **v} for k, v in preds.items()))
        out[name] = preds
    print("done")


if __name__ == "__main__":
    main()
