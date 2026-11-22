"""Only allowed Telegram users may control Jobby.

An empty allowlist means nobody. Unauthorized users still get their own ID
back, so the first setup step is simply messaging the bot and copying the ID
into ``JOBBY_TELEGRAM_ALLOWED_IDS``.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from .render import render_unauthorized

log = logging.getLogger("jobby.bot")


class AllowlistMiddleware(BaseMiddleware):
    def __init__(self, allowed_user_ids: tuple[int, ...]) -> None:
        self.allowed = set(allowed_user_ids)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None and user.id in self.allowed:
            return await handler(event, data)

        if user is None:
            # Channel posts and anonymous admins have no user to allowlist.
            log.warning("ignoring an update without a user")
            return None

        log.warning(
            "unauthorized Telegram user id=%s username=%s",
            user.id,
            getattr(user, "username", None),
        )
        if isinstance(event, Message):
            await event.answer(render_unauthorized(user.id))
        elif isinstance(event, CallbackQuery):
            try:
                await event.answer(
                    "Not authorized. Message me /start to see your Telegram ID.",
                    show_alert=True,
                )
            except Exception:  # noqa: BLE001 - an expired callback must not break polling
                log.debug("could not answer unauthorized callback", exc_info=True)
        return None
