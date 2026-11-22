"""Command line: python -m jobby <command>.

  run      rank all listings and evaluate the next ones (Ctrl+C stops safely)
  serve    start the web UI, API and Telegram bot
  bot      start only the Telegram bot (the API must already be running)
  search   show what the pre-search would do (no model calls)
  tags     show or refresh the resume technologies (config/resume_tags.yaml)
  label    label real listings yes/no for the benchmark
  bench    measure the search and the determinator against your labels
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter

from .config import load_config, load_env_file


def _cmd_run(cfg, args) -> int:
    from .determinator.runner import run

    summary = run(cfg, limit=args.limit, redecide_all=args.redecide, dry_run=args.dry_run, model=args.model,
                  tech_extractor=args.tech_extractor, text_only=args.text_only)
    counts = summary.get("counts")
    if counts:
        print(f"done: {counts}")
    return 0


def _cmd_serve(cfg, args) -> int:
    from .api import serve

    serve(cfg, start_bot=not args.no_bot)
    return 0


def _cmd_bot(cfg, args) -> int:
    from .bot import run_bot

    run_bot(cfg)
    return 0


def _cmd_search(cfg, args) -> int:
    from .bench import _ranked

    ranked, listings, _ = _ranked(cfg)
    live = [item for item in ranked if item.excluded is None and item.dup_of is None]
    reasons = Counter((item.excluded or "").split(" (")[0] for item in ranked if item.excluded)
    print(f"{len(ranked)} current listings")
    print(f"  excluded: {sum(reasons.values())}")
    for reason, count in reasons.most_common(10):
        print(f"    {count:>6}  {reason}")
    print(f"  duplicates: {sum(1 for i in ranked if i.dup_of and not i.excluded)}")
    print(f"  candidates: {len(live)}  bands: {dict(sorted(Counter(i.band for i in live).items()))}")
    print(f"\ntop {args.top}:")
    for item in live[: args.top]:
        f = item.features
        print(f"  {item.band} {item.score:5.2f}  {f.title[:55]:55}  {f.company[:22]:22}  {'; '.join(item.signals)[:80]}")
    return 0


def _cmd_tags(cfg, args) -> int:
    from .config import resolve_ollama_url
    from .determinator.resume_tags import known_technologies
    from .tags import load_tags

    base_url = resolve_ollama_url(cfg) if args.refresh or not cfg.resume.tags.is_file() else None
    known = known_technologies(cfg, load_tags(cfg.resume.tag_aliases), base_url=base_url, refresh=args.refresh)
    print(f"{cfg.resume.tags} ({len(known)} canonical):")
    print("  " + ", ".join(known))
    return 0


def _cmd_label(cfg, args) -> int:
    from .bench import label

    label(cfg, count=args.count, seed=args.seed)
    return 0


def _cmd_bench(cfg, args) -> int:
    from .bench import bench

    report = bench(cfg, models=args.models or [cfg.ollama.model])
    print(f"report: {report}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobby", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="path to jobby.yaml (default: config/jobby.yaml)")
    parser.add_argument("--sample", help="run as a sample candidate from samples/ (demo mode)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="rank and evaluate listings")
    p.add_argument("--limit", type=int, help="evaluate at most this many listings")
    p.add_argument("--redecide", action="store_true", help="re-apply criteria.yaml to every stored result")
    p.add_argument("--dry-run", action="store_true", help="rank and report only")
    p.add_argument("--model", help="override ollama.model")
    p.add_argument("--tech-extractor", choices=["llm", "logreg"],
                   help="override determinator.tech_extractor for this run")
    p.add_argument("--text-only", action="store_true",
                   help="evaluate only listings whose board gives no technology lists")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("serve", help="start the web UI, API and Telegram bot")
    p.add_argument("--no-bot", action="store_true", help="do not start the Telegram bot")
    p.set_defaults(func=_cmd_serve)

    p = sub.add_parser("bot", help="start only the Telegram bot (API must be running)")
    p.set_defaults(func=_cmd_bot)

    p = sub.add_parser("search", help="show the pre-search result")
    p.add_argument("--top", type=int, default=30)
    p.set_defaults(func=_cmd_search)

    p = sub.add_parser("tags", help="show or refresh resume technologies")
    p.add_argument("--refresh", action="store_true", help="re-extract from the resume (overwrites your edits)")
    p.set_defaults(func=_cmd_tags)

    p = sub.add_parser("label", help="label listings for the benchmark")
    p.add_argument("--count", type=int, default=30)
    p.add_argument("--seed", type=int, default=7)
    p.set_defaults(func=_cmd_label)

    p = sub.add_parser("bench", help="benchmark against your labels")
    p.add_argument("--models", nargs="+", help="models to compare (default: ollama.model)")
    p.set_defaults(func=_cmd_bench)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config, sample=args.sample)
    return args.func(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
