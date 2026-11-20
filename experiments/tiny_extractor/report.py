"""Collect every method's predictions into out/report.md.

python -m experiments.tiny_extractor.report
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from jobby.search.normalize import is_non_tech

from . import probs
from .common import OUT, read_jsonl
from .metrics import evaluate, known_technologies, max_missing_required

PREDS = OUT / "preds"
COLS = ["req_precision", "req_recall", "req_f1", "nice_f1", "decision_agreement", "decision_balanced_acc",
        "false_reject_rate", "false_pass_rate", "missing_count_mae"]


def load_preds(path: Path) -> tuple[dict[str, dict], list[dict]]:
    rows = list(read_jsonl(path))
    return {r["job_id"]: r for r in rows}, rows


def ollama_size(model: str) -> int | None:
    try:
        import httpx

        from jobby.config import load_config, resolve_ollama_url

        url = resolve_ollama_url(load_config())
        for m in httpx.get(url + "/api/tags", timeout=5).json()["models"]:
            if m["name"] == model:
                return int(m["size"])
    except Exception:  # noqa: BLE001 - size is decoration only
        return None
    return None


def human_bytes(n: int | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def table(rows: list[tuple[str, dict]], extra: list[str]) -> list[str]:
    head = ["method", *COLS, *extra]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for name, res in rows:
        lines.append("| " + " | ".join([name, *(str(res.get(c, "")) for c in COLS + extra)]) + " |")
    return lines


def main() -> None:
    known, max_missing = known_technologies(), max_missing_required()
    labeled = list(read_jsonl(OUT / "labeled.jsonl"))
    test = [x for x in labeled if x["split"] == "test"]
    eval_ids = set(json.loads((OUT / "eval_small_ids.json").read_text()))
    small = [x for x in test if x["job_id"] in eval_ids]
    stats = json.loads((OUT / "dataset_stats.json").read_text())

    sizes: dict[str, str] = {}
    nice_threshold: dict[str, float] = {}
    for path in OUT.glob("results_*.json"):
        for name, res in json.loads(path.read_text()).items():
            if res.get("model_bytes"):
                sizes[name] = human_bytes(res["model_bytes"])
            if res.get("t_nice") is not None:
                nice_threshold[name] = res["t_nice"]

    small_rows, full_rows, board_rows = [], [], []
    speed: dict[str, float | None] = {}
    for path in sorted(PREDS.glob("*.jsonl")):
        name = path.stem
        if name.startswith("target-"):
            continue
        preds, rows = load_preds(path)
        secs = [r["seconds"] for r in rows if r.get("seconds") is not None]
        speed[name] = statistics.mean(secs) if secs else None
        if name.startswith("llm-"):
            stem, tag = name[4:].rsplit("-", 1)  # llm-qwen3.5-2b -> qwen3.5:2b
            model = f"{stem}:{tag}"
            sizes.setdefault(name, human_bytes(ollama_size(model)))
            errors = sum(1 for r in rows if r.get("error"))
        else:
            errors = 0
        res = evaluate(preds, small, known=known, max_missing=max_missing)
        res["s/listing"] = f"{speed[name]:.3f}" if speed[name] is not None else "~0"
        res["size"] = sizes.get(name, "0 (rules)" if name.startswith("rule-") else "?")
        res["errors"] = errors
        small_rows.append((name, res))
        if sum(1 for x in test if x["job_id"] in preds) >= 0.95 * len(test):
            full = evaluate(preds, test, known=known, max_missing=max_missing)
            full_rows.append((name, full))
            for board in ("justjoin", "nofluff"):
                part = [x for x in test if x["board"] == board]
                r = evaluate(preds, part, known=known, max_missing=max_missing)
                board_rows.append((f"{name} · {board} ({len(part)})", r))
    # Verdict-tuned variants of the probabilistic methods (threshold chosen on dev).
    dev = [x for x in labeled if x["split"] == "dev"]
    tuned_notes = []
    for path in sorted(probs.PROBS.glob("*_test.jsonl")):
        name = path.stem.removesuffix("_test")
        t = probs.verdict_tuned(name, dev, known=known, max_missing=max_missing)
        preds = probs.preds_at(probs.load(name, "test"), t, nice_threshold.get(name, 2.0))
        for x in test:
            preds.setdefault(x["job_id"], {"required": [], "nice": []})
        label = f"{name} (verdict-tuned, t={t})"
        res = evaluate(preds, small, known=known, max_missing=max_missing)
        res.update({"s/listing": next((r["s/listing"] for n, r in small_rows if n == name), "?"),
                    "size": sizes.get(name, "?"), "errors": 0})
        small_rows.append((label, res))
        full_rows.append((label, evaluate(preds, test, known=known, max_missing=max_missing)))
        tuned_notes.append(label)
    small_rows.sort(key=lambda kv: -kv[1]["req_f1"])
    full_rows.sort(key=lambda kv: -kv[1]["req_f1"])

    ceiling_small = evaluate({}, small, known=known, max_missing=max_missing)
    ceiling_full = evaluate({}, test, known=known, max_missing=max_missing)

    lines = [
        "# Tiny extractor experiment",
        "",
        "Task: from a job description alone, predict the technologies the board lists as **required**",
        "(and nice-to-have). Truth = justjoin / nofluff board lists, test companies never seen in training.",
        "",
        "## Dataset",
        "",
        f"- labeled listings (after dropping {stats['dropped'].get('duplicate description', 0)} duplicate descriptions): "
        + ", ".join(f"{k} {v['listings']}" for k, v in stats["splits"].items()),
        f"- board-required technologies that the description mentions at all: "
        f"{stats['splits']['test']['required_found_in_text']:.0%} (test) -> recall ceiling for text-only methods",
        f"- decision rule: more than {max_missing} required technologies missing from the resume -> no "
        f"(board lists say no for {ceiling_full['board_says_no_rate']:.0%} of test listings)",
        "",
        f"## All methods, same {len(small)} test listings",
        "",
        f"Recall ceiling on these listings: {ceiling_small['req_recall_ceiling']}.",
        "",
        *table(small_rows, ["s/listing", "size", "errors"]),
        "",
        f"## Cheap methods, full test set ({len(test)} listings)",
        "",
        *table(full_rows, []),
        "",
        "## By board (full test set)",
        "",
        *table(board_rows, []),
        "",
    ]

    # -- target boards: agreement with stored qwen3.5:2b extractions -------------------
    target = {x["job_id"]: x for x in read_jsonl(OUT / "target.jsonl")}
    with_qwen = [x for x in target.values() if x.get("qwen")]
    tgt_paths = sorted(PREDS.glob("target-*.jsonl"))
    if tgt_paths:
        lines += ["## Target boards (bulldog, olx, nofluff without lists): no labels", "",
                  f"{len(target)} listings; jobby stored a qwen3.5:2b extraction for {len(with_qwen)} of them.", "",
                  "| method | avg required / listing | rule says no | Jaccard vs qwen (required) | same verdict as qwen |",
                  "|---|---|---|---|---|"]

        def missing(names) -> int:
            return sum(1 for n in names if n not in known and not is_non_tech(n))

        q_req = [len(x["qwen"]["required"]) for x in with_qwen]
        q_no = sum(missing(set(x["qwen"]["required"])) > max_missing for x in with_qwen)
        lines.append(f"| qwen3.5:2b (stored, {len(with_qwen)}) | {statistics.mean(q_req):.1f} | {q_no / len(with_qwen):.0%} | - | - |")
        examples = {}
        for path in tgt_paths:
            name = path.stem.removeprefix("target-")
            preds, _ = load_preds(path)
            n_req = [len(preds[j]["required"]) for j in target]
            no = sum(missing(set(preds[j]["required"])) > max_missing for j in target)
            jac, same = [], 0
            for x in with_qwen:
                a, b = set(preds[x["job_id"]]["required"]), set(x["qwen"]["required"])
                jac.append(len(a & b) / len(a | b) if a | b else 1.0)
                same += (missing(a) > max_missing) == (missing(b) > max_missing)
            lines.append(f"| {name} (all {len(target)}) | {statistics.mean(n_req):.1f} | {no / len(target):.0%} | "
                         f"{statistics.mean(jac):.2f} | {same / len(with_qwen):.0%} |")
            examples[name] = preds
        lines += ["", "### Side by side (target listings with a stored qwen extraction)", ""]
        for x in with_qwen[:6]:
            lines.append(f"**{x['board']} · {x['title'][:70]}**")
            lines.append(f"- qwen3.5:2b: {', '.join(x['qwen']['required']) or '-'}")
            for name, preds in examples.items():
                lines.append(f"- {name}: {', '.join(preds[x['job_id']]['required']) or '-'}")
            lines.append("")

    weights_path = OUT / "logreg_weights.json"
    if weights_path.exists():
        w = json.loads(weights_path.read_text())
        lines += ["## What the linear model learned", "",
                  "Toward required: " + ", ".join(f"`{n}`" for n in w["toward_required"][:20]), "",
                  "Toward other: " + ", ".join(f"`{n}`" for n in w["toward_other"][:20]), ""]

    report = "\n".join(lines)
    (OUT / "report.md").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
