"""Jobby entry point.

Runs the determinator batch over all listings first, then opens the web UI.
Ctrl+C during the batch stops it (everything evaluated is saved) and continues
to the UI.

  python main.py              batch, then UI (and the Telegram bot when configured)
  python main.py --ui-only    UI only
  python main.py --no-bot     do not start the Telegram bot
  python main.py --limit 50   evaluate at most 50 listings this run
  python main.py --sample java-fullstack   demo as a sample candidate
"""

from __future__ import annotations

import argparse
import sys

from jobby.config import load_config, load_env_file


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = argparse.ArgumentParser(description="Run the Jobby batch, then the web UI.")
    parser.add_argument("--ui-only", action="store_true", help="skip the batch")
    parser.add_argument("--no-bot", action="store_true", help="do not start the Telegram bot")
    parser.add_argument("--limit", type=int, help="evaluate at most this many listings")
    parser.add_argument("--config", help="path to jobby.yaml")
    parser.add_argument("--sample", help="run as a sample candidate from samples/ (demo mode)")
    args = parser.parse_args(argv)
    cfg = load_config(args.config, sample=args.sample)

    if not args.ui_only:
        from jobby.determinator.runner import run

        summary = run(cfg, limit=args.limit)
        if summary.get("counts"):
            print(f"batch: {summary['counts']}")

    from jobby.api import serve

    serve(cfg, start_bot=not args.no_bot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
