"""Build and run the aiogram dispatcher.

``BotRunner`` is used when the bot starts inside the API process (the default
``python main.py`` / ``python -m jobby serve`` path). ``run_bot`` is the
standalone ``python -m jobby bot`` path and expects the API to be running.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from ..config import Config, ConfigError
from .client import JobbyAPI
from .handlers import router
from .middleware import AllowlistMiddleware
from .tokens import TokenMap

log = logging.getLogger("jobby.bot")

BOT_COMMANDS = [
    BotCommand(command="menu", description="Main menu"),
    BotCommand(command="review", description="Review listings one at a time"),
    BotCommand(command="resumes", description="Resume queue: download and mark applied"),
    BotCommand(command="help", description="How the bot works"),
    BotCommand(command="id", description="Show your Telegram ID"),
]


@dataclass
class BotApp:
    bot: Bot
    dp: Dispatcher
    api: JobbyAPI
    tokens: TokenMap


def build_bot_app(cfg: Config) -> BotApp:
    token = cfg.telegram.token
    if not token:
        raise ConfigError(
            "Telegram bot token is not set. Set JOBBY_TELEGRAM_TOKEN "
            "(or TELEGRAM_BOT_TOKEN) to the token from @BotFather."
        )

    bot = Bot(
        token=token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    api = JobbyAPI(cfg.telegram.api_url)
    tokens = TokenMap()
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    allowlist = AllowlistMiddleware(cfg.telegram.allowed_user_ids)
    dp.message.middleware(allowlist)
    dp.callback_query.middleware(allowlist)

    if not cfg.telegram.allowed_user_ids:
        log.warning(
            "Telegram allowlist is empty: nobody can use the bot. Message the bot "
            "once and it replies with your ID; put that in JOBBY_TELEGRAM_ALLOWED_IDS "
            "and restart."
        )
    return BotApp(bot=bot, dp=dp, api=api, tokens=tokens)


async def _set_commands(bot: Bot) -> None:
    try:
        await bot.set_my_commands(BOT_COMMANDS)
    except Exception:  # noqa: BLE001 - a bad token is reported by polling itself
        log.warning("could not set the bot command list", exc_info=True)


def _poll_kwargs(app: BotApp) -> dict[str, object]:
    # aiogram injects these into handlers by name (api, tokens).
    return {"api": app.api, "tokens": app.tokens}


def _polling_timeout(cfg: Config) -> int:
    return max(1, int(cfg.telegram.poll_timeout_s))


class BotRunner:
    """Start and stop the bot inside an existing asyncio loop (the API process)."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.app: BotApp | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.app = build_bot_app(self.cfg)
        self._task = asyncio.create_task(self._run(), name="jobby-telegram-bot")
        self._task.add_done_callback(self._finished)

    async def _run(self) -> None:
        assert self.app is not None
        # uvicorn runs lifespan startup before it accepts connections; give the
        # socket a moment so the first /start can reach /api/stats.
        await asyncio.sleep(0.5)
        await _set_commands(self.app.bot)
        log.info(
            "Telegram bot polling at %s; %d allowed user(s)",
            self.cfg.telegram.api_url,
            len(self.cfg.telegram.allowed_user_ids),
        )
        await self.app.dp.start_polling(
            self.app.bot,
            handle_signals=False,
            close_bot_session=False,
            polling_timeout=_polling_timeout(self.cfg),
            **_poll_kwargs(self.app),
        )

    def _finished(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("Telegram bot stopped: %s", exc)

    async def stop(self) -> None:
        if self.app is None:
            return
        try:
            await self.app.dp.stop_polling()
        except Exception:  # noqa: BLE001 - shutdown must not fail the API
            log.debug("stop_polling failed", exc_info=True)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                log.debug("bot task ended with an error", exc_info=True)
        await self.app.api.close()
        await self.app.bot.session.close()
        log.info("Telegram bot stopped")


async def _run_forever(cfg: Config) -> None:
    app = build_bot_app(cfg)
    try:
        await _set_commands(app.bot)
        log.info(
            "Telegram bot polling at %s; %d allowed user(s)",
            cfg.telegram.api_url,
            len(cfg.telegram.allowed_user_ids),
        )
        await app.dp.start_polling(
            app.bot,
            close_bot_session=False,
            polling_timeout=_polling_timeout(cfg),
            **_poll_kwargs(app),
        )
    finally:
        await app.api.close()
        await app.bot.session.close()


def run_bot(cfg: Config) -> None:
    """Standalone bot. The Jobby API must already be running."""
    if not cfg.telegram.token:
        raise ConfigError(
            "Telegram bot token is not set. Set JOBBY_TELEGRAM_TOKEN "
            "(or TELEGRAM_BOT_TOKEN) to the token from @BotFather."
        )
    asyncio.run(_run_forever(cfg))
