"""Baseline: the production extraction (qwen3.5:2b, prompt extract-v2) on the
eval_small test listings. Resumable: listings already in the output are skipped.

python -m experiments.tiny_extractor.eval_qwen [--model qwen3.5:2b]
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

from jobby.config import load_config, resolve_ollama_url
from jobby.determinator import extract as extraction

from .common import OUT, canon, read_jsonl, tags


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    args = ap.parse_args()
    cfg = load_config()
    model = args.model or cfg.ollama.model
    base_url = resolve_ollama_url(cfg)
    t = tags()
    ids = set(json.loads((OUT / "eval_small_ids.json").read_text()))
    listings = [x for x in read_jsonl(OUT / "labeled.jsonl") if x["job_id"] in ids]
    out_path = OUT / "preds" / f"llm-{model.replace(':', '-')}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = {r["job_id"] for r in read_jsonl(out_path)} if out_path.exists() else set()
    print(f"{model} @ {base_url}: {len(listings)} listings, {len(done)} already done")
    with out_path.open("a", encoding="utf-8") as fh:
        for i, x in enumerate(listings, 1):
            if x["job_id"] in done:
                continue
            listing = SimpleNamespace(title=x["title"], company=x["company"], description=x["description"])
            prompt = extraction.build_prompt(listing, with_technologies=True)
            row = {"job_id": x["job_id"], "required": [], "nice": [], "seconds": None, "error": None}
            if not extraction.fits(prompt, num_ctx=cfg.ollama.num_ctx, num_predict=cfg.ollama.num_predict):
                row["error"] = "too long for num_ctx (production skips these)"
            else:
                res = extraction.extract(
                    listing, base_url=base_url, model=model, num_ctx=cfg.ollama.num_ctx,
                    num_predict=cfg.ollama.num_predict, temperature=cfg.ollama.temperature,
                    timeout_s=300, with_technologies=True,
                )
                if res.result is None:
                    # Ollama unreachable: stop rather than record it as a model failure.
                    raise SystemExit(f"Ollama request failed, stopping (re-run to resume): {res.error}")
                if res.result is not None:
                    row.update(seconds=round(res.result.wall_s, 2), prompt_tokens=res.result.prompt_tokens,
                               eval_tokens=res.result.eval_tokens)
                if res.ok:
                    row["required"] = canon(res.data.get("required_technologies"), t)
                    row["nice"] = canon(res.data.get("nice_to_have_technologies"), t)
                    row["raw_required"] = res.data.get("required_technologies")
                row["error"] = res.error
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"{i}/{len(listings)} {row['seconds']}s req={len(row['required'])} {x['title'][:50]}", flush=True)


if __name__ == "__main__":
    main()
