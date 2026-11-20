"""The tiny trained model: a 6-layer multilingual MiniLM fine-tuned to label
(listing, technology) candidates as required / nice / other.

CPU-only: the embedding matrix is frozen (it is ~80% of the parameters), so
only the transformer layers and the classifier head train.

python -m experiments.tiny_extractor.train_encoder [--train-n 24000] [--epochs 1]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import time
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

from . import probs
from .baselines import by_split, from_probs, save_preds, tune
from .common import OUT, Finder, read_jsonl
from .features import candidates, encoder_text
from .metrics import evaluate, known_technologies, max_missing_required

MODEL = "nreimers/mMiniLMv2-L6-H384-distilled-from-XLMR-Large"
LABELS = ["required", "nice", "other"]


def batches(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def encode(tok, cands: list[dict], max_len: int):
    pairs = [encoder_text(c) for c in cands]
    return tok([a for a, _ in pairs], [b for _, b in pairs], truncation="only_second",
               max_length=max_len, padding=True, return_tensors="pt")


@torch.inference_mode()
def predict(model, tok, cands: list[dict], max_len: int, batch: int = 128) -> np.ndarray:
    model.eval()
    out = []
    for chunk in batches(cands, batch):
        logits = model(**encode(tok, chunk, max_len)).logits
        out.append(torch.softmax(logits, dim=-1).numpy())
    return np.concatenate(out) if out else np.zeros((0, 3))


def dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train-n", type=int, default=24000)
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--max-len", type=int, default=128)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=8e-5)
    ap.add_argument("--name", default="encoder-minilm-l6")
    # This hybrid CPU (4P+8E+2LP) trains ~6x faster on 6 threads than on all 14.
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args()
    torch.manual_seed(0)
    random.seed(0)
    torch.set_num_threads(args.threads)

    train = list(read_jsonl(OUT / "cands_train.jsonl"))
    random.shuffle(train)
    train = train[: args.train_n]
    dev = list(read_jsonl(OUT / "cands_dev.jsonl"))
    print(f"train {len(train)} candidates, dev {len(dev)}", flush=True)

    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL, num_labels=3, dtype=torch.float32)
    for p in model.base_model.embeddings.parameters():
        p.requires_grad = False
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    print(f"{MODEL}: {total / 1e6:.0f}M parameters, {trainable / 1e6:.1f}M trainable", flush=True)

    steps = int(len(train) * args.epochs / args.batch)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.01)
    sched = get_linear_schedule_with_warmup(opt, int(0.06 * steps), steps)
    loss_fn = torch.nn.CrossEntropyLoss()
    model.train()
    t0 = time.perf_counter()
    step, seen, running = 0, 0, 0.0
    while step < steps:
        random.shuffle(train)
        for chunk in batches(train, args.batch):
            if step >= steps:
                break
            enc = encode(tok, chunk, args.max_len)
            y = torch.tensor([LABELS.index(c["label"]) for c in chunk])
            loss = loss_fn(model(**enc).logits, y)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step(); sched.step(); opt.zero_grad()
            step += 1; seen += len(chunk); running = 0.98 * running + 0.02 * loss.item() if step > 1 else loss.item()
            if step % 50 == 0 or step == steps:
                rate = seen / (time.perf_counter() - t0)
                print(f"step {step}/{steps} loss {running:.3f} {rate:.1f} ex/s eta {(steps - step) * args.batch / rate / 60:.0f} min", flush=True)
    train_s = time.perf_counter() - t0

    probs_dev = predict(model, tok, dev, args.max_len)
    test_cands = list(read_jsonl(OUT / "cands_test.jsonl"))
    probs.dump(f"{args.name}-fp32", "dev", dev, probs_dev)
    probs.dump(f"{args.name}-fp32", "test", test_cands, predict(model, tok, test_cands, args.max_len))
    splits = by_split()
    t_req, t_nice = tune(dev, probs_dev, splits["dev"])
    print(f"thresholds t_req={t_req} t_nice={t_nice}", flush=True)

    save_dir = OUT / "models" / args.name
    if save_dir.exists():
        shutil.rmtree(save_dir)
    model.save_pretrained(save_dir)
    tok.save_pretrained(save_dir)

    # End-to-end on the test listings, one listing at a time (as jobby would run it).
    finder_raw = json.loads((OUT / "finder.json").read_text())
    finder = Finder(terms=finder_raw["terms"], max_words=finder_raw["max_words"])
    known, max_missing = known_technologies(), max_missing_required()
    results = {}
    variants = {"fp32": model}
    variants["int8"] = torch.ao.quantization.quantize_dynamic(model, {torch.nn.Linear}, dtype=torch.qint8)
    for label, m in variants.items():
        preds: dict[str, dict] = {}
        t1 = time.perf_counter()
        for x in splits["test"]:
            cs = candidates({**x, "mentions": finder.mentions(x["description"])})
            if cs:
                preds.update(from_probs(cs, predict(m, tok, cs, args.max_len, batch=64), t_req, t_nice))
            preds.setdefault(x["job_id"], {"required": [], "nice": []})
        per_listing = (time.perf_counter() - t1) / len(splits["test"])
        name = f"{args.name}-{label}"
        save_preds(name, preds, round(per_listing, 4))
        res = evaluate(preds, splits["test"], known=known, max_missing=max_missing)
        res.update(seconds_per_listing=round(per_listing, 4), train_minutes=round(train_s / 60, 1),
                   train_candidates=len(train), parameters_m=round(total / 1e6), trainable_m=round(trainable / 1e6, 1),
                   t_req=t_req, t_nice=t_nice)
        if label == "fp32":
            res["model_bytes"] = dir_bytes(save_dir)
        else:
            qpath = OUT / "models" / f"{args.name}-int8.pt"
            torch.save(m.state_dict(), qpath)
            res["model_bytes"] = qpath.stat().st_size
        results[name] = res
        print(name, res, flush=True)
    (OUT / f"results_{args.name}.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
