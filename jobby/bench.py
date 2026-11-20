"""Labeled set + benchmark.

`python -m jobby label` shows you a mixed sample of real listings and records
your yes/no in config/labels.yaml. `python -m jobby bench` then measures
against those labels:
  * the search: does any listing you said yes to get excluded, merged as a
    duplicate, or ranked into a low band?
  * the determinator, per model: agreement with your labels, the listings it
    got wrong and why, and seconds per listing.
Results go to bench/<timestamp>/report.md.
"""

from __future__ import annotations

import json
import random
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .config import Config, load_criteria, resolve_ollama_url
from .data.duck import Listing, Source
from .determinator import extract as extraction
from .determinator.decide import decide, missing_required
from .determinator.resume_tags import known_technologies
from .determinator.runner import facts_from_features
from .search.index import Ranked, rank
from .tags import load_tags

LABELS_PATH = "config/labels.yaml"


def _labels_file(cfg: Config) -> Path:
    return cfg.project_dir / LABELS_PATH


def load_labels(cfg: Config) -> dict[str, dict[str, Any]]:
    path = _labels_file(cfg)
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(key): value for key, value in (raw.get("labels") or {}).items()}


def save_labels(cfg: Config, labels: dict[str, dict[str, Any]]) -> None:
    path = _labels_file(cfg)
    header = (
        "# Your yes/no verdicts on real listings (python -m jobby label).\n"
        "# Used by `python -m jobby bench` to measure the search and the determinator.\n\n"
    )
    path.write_text(
        header + yaml.safe_dump({"labels": labels}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _ranked(cfg: Config) -> tuple[list[Ranked], dict[str, Listing], list[str]]:
    tags = load_tags(cfg.resume.tag_aliases)
    known = known_technologies(cfg, tags, base_url=None)
    with Source(cfg) as source:
        listings = {item.job_id: item for item in source.current()}
    ranked = rank(listings.values(), tags=tags, known=known, criteria=load_criteria(cfg), cfg=cfg)
    return ranked, listings, known


def pick_sample(ranked: list[Ranked], count: int, seed: int) -> list[Ranked]:
    """Mostly likely matches, plus low bands and exclusions to test the search."""
    rng = random.Random(seed)
    live = [item for item in ranked if item.excluded is None and item.dup_of is None]
    pools = [
        ([i for i in live if i.band in {"A", "B"}], 0.45),
        ([i for i in live if i.band == "C"], 0.25),
        ([i for i in live if i.band == "D"], 0.15),
        ([i for i in ranked if i.excluded is not None and i.dup_of is None], 0.15),
    ]
    picked: list[Ranked] = []
    for pool, share in pools:
        take = min(len(pool), max(1, round(count * share)))
        picked.extend(rng.sample(pool, take))
    return picked[:count]


def label(cfg: Config, *, count: int = 30, seed: int = 7) -> None:
    ranked, listings, _ = _ranked(cfg)
    labels = load_labels(cfg)
    sample = [item for item in pick_sample(ranked, count + len(labels), seed) if item.features.job_id not in labels]
    sample = sample[:count]
    print(f"{len(labels)} listings labeled so far. Answer y / n, s to skip, q to stop.\n")
    for number, item in enumerate(sample, start=1):
        listing = listings[item.features.job_id]
        f = item.features
        print("=" * 80)
        print(f"[{number}/{len(sample)}] {listing.title} — {listing.company} ({listing.board})")
        print(f"url: {listing.url}")
        print(f"work mode: {f.work_mode or 'unknown'} ({f.work_mode_source or '-'}) · "
              f"seniority: {', '.join(f.levels) or 'unknown'} · years: {f.years or '-'}")
        if f.techs_required is not None:
            print(f"required: {', '.join(f.techs_required) or '-'}")
            print(f"nice to have: {', '.join(f.techs_nice or []) or '-'}")
        else:
            print(f"tags: {', '.join(f.techs_tags) or '-'}")
        print("-" * 80)
        print(textwrap.shorten(listing.description, 1500, placeholder=" …"))
        while True:
            answer = input("\nWorth applying? [y/n/s/q] ").strip().lower()
            if answer in {"y", "n", "s", "q"}:
                break
        if answer == "q":
            break
        if answer == "s":
            continue
        note = input("optional note (enter to skip): ").strip()
        labels[listing.job_id] = {
            "label": "yes" if answer == "y" else "no",
            "title": listing.title,
            "company": listing.company,
            **({"note": note} if note else {}),
        }
        save_labels(cfg, labels)
    print(f"\n{len(labels)} labels saved to {_labels_file(cfg)}")


def bench(cfg: Config, *, models: list[str]) -> Path:
    labels = load_labels(cfg)
    if not labels:
        raise SystemExit("no labels yet: run `python -m jobby label` first")
    tags = load_tags(cfg.resume.tag_aliases)
    criteria = load_criteria(cfg)
    ranked, listings, known = _ranked(cfg)
    by_id = {item.features.job_id: item for item in ranked}
    base_url = resolve_ollama_url(cfg)
    out_dir = cfg.paths.bench_dir / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Labeled benchmark",
        "",
        f"- Run: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC · labels: {len(labels)} "
        f"({sum(1 for v in labels.values() if v['label'] == 'yes')} yes)",
        f"- Models: {', '.join(models)} · num_ctx {cfg.ollama.num_ctx} · num_predict {cfg.ollama.num_predict}",
        "",
        "## Search (does it bury listings you said yes to?)",
        "",
        "| label | band | excluded / duplicate | title |",
        "|---|---|---|---|",
    ]
    present = [job_id for job_id in labels if job_id in by_id]
    for job_id in present:
        item = by_id[job_id]
        lab = labels[job_id]["label"]
        flag = item.excluded or (f"duplicate of {item.dup_of}" if item.dup_of else "")
        lines.append(f"| {lab} | {item.band} | {flag} | {item.features.title[:60]} |")
    yes_lost = [j for j in present if labels[j]["label"] == "yes" and by_id[j].excluded]
    lines += ["", f"**Labeled yes but excluded by the search: {len(yes_lost)}**", ""]
    missing = [j for j in labels if j not in by_id]
    if missing:
        lines.append(f"{len(missing)} labeled listing(s) are no longer current and were skipped.")

    runs: list[dict[str, Any]] = []
    for model in models:
        lines += [f"## Determinator: {model}", "", "| label | verdict | chance | s | reasons | title |", "|---|---|---|---|---|---|"]
        agree = total = 0
        seconds: list[float] = []
        for job_id in present:
            item = by_id[job_id]
            listing = listings[job_id]
            facts = facts_from_features(item.features)
            mode = "rules"
            wall = 0.0
            if not (facts.required_board is not None and len(missing_required(facts, tags, set(known))) > criteria.max_missing_required):
                mode = "model"
                result = extraction.extract(
                    listing, base_url=base_url, model=model, num_ctx=cfg.ollama.num_ctx,
                    num_predict=cfg.ollama.num_predict, temperature=cfg.ollama.temperature,
                    timeout_s=cfg.ollama.timeout_s, with_technologies=facts.required_board is None,
                )
                if result.result is not None:
                    wall = result.result.wall_s
                    seconds.append(wall)
                if not result.ok:
                    lines.append(f"| {labels[job_id]['label']} | error | | {wall:.0f} | {result.error} | {listing.title[:50]} |")
                    runs.append({"model": model, "job_id": job_id, "error": result.error})
                    continue
                facts.model = result.data
            decision = decide(facts, tags=tags, known=known, criteria=criteria)
            lab = labels[job_id]["label"]
            total += 1
            agree += decision.worth_it == lab
            mark = "" if decision.worth_it == lab else " ✗"
            lines.append(
                f"| {lab} | {decision.worth_it}{mark} | {decision.chance} | {wall:.0f} | "
                f"{'; '.join(decision.reasons_no) or '-'} | {listing.title[:50]} |"
            )
            runs.append({"model": model, "job_id": job_id, "label": lab, "mode": mode, "wall_s": wall,
                         "decision": decision.__dict__, "facts": facts.__dict__})
            print(f"  {model} {decision.worth_it:>3} (label {lab}) {wall:5.1f}s {listing.title[:60]}", flush=True)
        mean = sum(seconds) / len(seconds) if seconds else 0
        lines += ["", f"**Agreement: {agree}/{total}** · model calls: {len(seconds)} · mean {mean:.1f} s per call", ""]

    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with (out_dir / "runs.jsonl").open("w", encoding="utf-8") as handle:
        for run in runs:
            handle.write(json.dumps(run, ensure_ascii=False, default=str) + "\n")
    return out_dir / "report.md"
