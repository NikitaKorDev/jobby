"""Telegram bot (aiogram) for Jobby.

The bot is a remote control for the first two web pages:

  Review   one listing at a time: Generate resume or Decline
  Resumes  one queue item at a time: download the DOCX, open the listing,
           mark it applied, retry a failure

It talks to Jobby's own HTTP API, so it never opens the SQLite store itself and
the resume worker keeps running in the API process. There is intentionally no
Applications status page in the bot.
"""

from __future__ import annotations

from .client import APIError, JobbyAPI
from .runner import BotApp, BotRunner, build_bot_app, run_bot
from .tokens import TokenMap

__all__ = [
    "APIError",
    "BotApp",
    "BotRunner",
    "JobbyAPI",
    "TokenMap",
    "build_bot_app",
    "run_bot",
]
