"""Telegram bot handlers.

Two pages, mirroring the web UI's first two pages:

  Review   one listing at a time, with Generate resume / Decline
  Resumes  one queue item at a time, with Download / Open listing / Mark applied

The Applications page is deliberately absent. Outcomes stay on the PC; the bot
only marks a listing as applied so it moves to that page there.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from .client import APIError, JobbyAPI
from .render import (
    clip,
    confirm_decline_keyboard,
    confirm_force_keyboard,
    document_keyboard,
    esc,
    menu_keyboard,
    queue_keyboard,
    render_confirm_decline,
    render_confirm_force,
    render_document_caption,
    render_help,
    render_listing,
    render_menu,
    render_queue_empty,
    render_queue_item,
    render_review_empty,
    review_keyboard,
    safe_url,
)
from .tokens import TokenMap

log = logging.getLogger("jobby.bot")
router = Router()
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# -- small helpers ----------------------------------------------------------


async def _edit(
    callback: CallbackQuery, text: str, keyboard: InlineKeyboardMarkup
) -> None:
    message = callback.message
    if message is None or getattr(message, "document", None) is not None:
        await callback.bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=keyboard,
            link_preview_options=NO_PREVIEW,
        )
        return
    try:
        await message.edit_text(
            text, reply_markup=keyboard, link_preview_options=NO_PREVIEW
        )
    except TelegramBadRequest as exc:
        lowered = str(exc).lower()
        if "message is not modified" in lowered:
            return
        if (
            "message can't be edited" in lowered
            or "message to edit not found" in lowered
            or "no text in the message" in lowered
        ):
            await callback.bot.send_message(
                callback.from_user.id,
                text,
                reply_markup=keyboard,
                link_preview_options=NO_PREVIEW,
            )
            return
        raise


async def _send(
    event: Message | CallbackQuery, text: str, keyboard: InlineKeyboardMarkup
) -> None:
    if isinstance(event, CallbackQuery):
        await _edit(event, text, keyboard)
    else:
        await event.answer(text, reply_markup=keyboard, link_preview_options=NO_PREVIEW)


async def _toast(callback: CallbackQuery, text: str, *, alert: bool = False) -> None:
    try:
        await callback.answer(clip(text, 190), show_alert=alert)
    except TelegramBadRequest:
        log.debug("could not answer callback query", exc_info=True)


async def _menu_counts(api: JobbyAPI) -> dict[str, Any]:
    try:
        return (await api.stats()).get("counts") or {}
    except APIError:
        return {}


def _queue_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    """Tally the whole queue by status, for the footer of each queue item."""
    counts = {"ready": 0, "queued": 0, "generating": 0, "failed": 0}
    for item in items:
        status = str(item.get("status") or "")
        if status in counts:
            counts[status] += 1
    return counts


# -- page 1: review ---------------------------------------------------------


async def show_menu(event: Message | CallbackQuery, api: JobbyAPI) -> None:
    try:
        counts = (await api.stats()).get("counts") or {}
        error = None
    except APIError as exc:
        counts, error = {}, exc.detail
    await _send(event, render_menu(counts, error), menu_keyboard(counts))


async def show_review(
    event: Message | CallbackQuery, api: JobbyAPI, tokens: TokenMap, offset: int
) -> None:
    user_id = event.from_user.id
    requested = max(0, int(offset))
    try:
        data = await api.listings(1, requested)
        total = int(data.get("total") or 0)
        items = list(data.get("items") or [])

        if total == 0 or not items:
            await _send(
                event,
                render_review_empty(),
                menu_keyboard(await _menu_counts(api)),
            )
            return

        # Rejecting or applying removes the row, so the last page can shrink.
        if requested > total - 1:
            requested = total - 1
            data = await api.listings(1, requested)
            items = list(data.get("items") or [])
            if not items:
                await _send(
                    event,
                    render_review_empty(),
                    menu_keyboard(await _menu_counts(api)),
                )
                return

        item = items[0]
        payload = {
            "job_id": item["job_id"],
            "title": item.get("title"),
            "company": item.get("company"),
            "url": item.get("url"),
        }
        token = tokens.put(user_id, payload)
        await _send(
            event,
            render_listing(item, requested, total),
            review_keyboard(requested, total, token, safe_url(item.get("url"))),
        )
    except APIError as exc:
        await _send(
            event,
            f"⚠️ <b>Could not load listings</b>\n\n{esc(exc.detail)}",
            menu_keyboard(await _menu_counts(api)),
        )


async def _apply(
    callback: CallbackQuery,
    api: JobbyAPI,
    tokens: TokenMap,
    token: str,
    payload: dict[str, Any],
    offset: int,
    *,
    force: bool,
) -> None:
    try:
        result = await api.apply(payload["job_id"], force=force)
    except APIError as exc:
        await _toast(callback, f"⚠️ {exc.detail}", alert=True)
        return

    kind = result.get("result")
    if kind == "queued":
        tokens.drop(callback.from_user.id, token)
        await _toast(callback, "Queued. A tailored resume will be generated.")
        await show_review(callback, api, tokens, offset)
    elif kind == "gone":
        tokens.drop(callback.from_user.id, token)
        await _toast(callback, "The listing is no longer online and was removed.", alert=True)
        await show_review(callback, api, tokens, offset)
    elif kind == "inconclusive":
        await _toast(callback, "Could not confirm it is online.")
        await _edit(
            callback,
            render_confirm_force(payload, str(result.get("detail") or "")),
            confirm_force_keyboard(token, offset),
        )
    else:
        await _toast(callback, f"Unexpected apply result: {kind}", alert=True)


async def _review_callback(
    callback: CallbackQuery,
    api: JobbyAPI,
    tokens: TokenMap,
    parts: list[str],
) -> None:
    action = parts[1] if len(parts) > 1 else ""
    user_id = callback.from_user.id

    if action == "s":
        offset = int(parts[2]) if len(parts) > 2 else 0
        await _toast(callback, "Refreshed.")
        await show_review(callback, api, tokens, offset)
        return

    if action in {"a", "af", "r", "ry"}:
        token = parts[2]
        offset = int(parts[3])
        payload = tokens.get(user_id, token)
        if not isinstance(payload, dict) or not payload.get("job_id"):
            await _toast(callback, "This button expired. Refresh the page.", alert=True)
            await show_review(callback, api, tokens, offset)
            return

        if action == "a":
            await _apply(callback, api, tokens, token, payload, offset, force=False)
        elif action == "af":
            await _apply(callback, api, tokens, token, payload, offset, force=True)
        elif action == "r":
            await _toast(callback, "")
            await _edit(
                callback,
                render_confirm_decline(payload),
                confirm_decline_keyboard(token, offset),
            )
        else:  # ry
            try:
                await api.reject(payload["job_id"])
            except APIError as exc:
                await _toast(callback, f"⚠️ {exc.detail}", alert=True)
                return
            tokens.drop(user_id, token)
            await _toast(callback, "Declined.")
            await show_review(callback, api, tokens, offset)
        return

    await _toast(callback, "Unknown button.")


# -- page 2: resume queue ---------------------------------------------------


async def _queue_view(
    state: FSMContext,
    api: JobbyAPI,
    *,
    refresh: bool,
    move: int,
) -> tuple[dict[str, Any] | None, int, int, list[dict[str, Any]]]:
    items = list((await api.queue()).get("items") or [])
    by_id = {item["job_id"]: item for item in items}
    session = await state.get_data()
    ids = list(session.get("queue_ids") or [])
    index = int(session.get("queue_index") or 0)

    if refresh or not ids:
        # Keep looking at the same listing when possible; the queue is reordered
        # by the worker, so the old numeric position is not stable.
        current = ids[index] if 0 <= index < len(ids) else None
        ids = [item["job_id"] for item in items]
        index = ids.index(current) if current in ids else min(max(index, 0), max(len(ids) - 1, 0))
    else:
        # Applied entries leave the queue: drop them from the snapshot and let
        # the next item slide into the same position.
        ids = [job_id for job_id in ids if job_id in by_id]
        if not ids and items:
            ids = [item["job_id"] for item in items]
        index = min(max(index, 0), max(len(ids) - 1, 0))

    if move and ids:
        index = max(0, min(index + move, len(ids) - 1))

    await state.update_data(queue_ids=ids, queue_index=index)
    item = by_id.get(ids[index]) if ids else None
    return item, index, len(ids), items


async def show_queue(
    event: Message | CallbackQuery,
    api: JobbyAPI,
    tokens: TokenMap,
    state: FSMContext,
    *,
    refresh: bool = False,
    move: int = 0,
) -> None:
    try:
        item, index, total, items = await _queue_view(
            state, api, refresh=refresh, move=move
        )
    except APIError as exc:
        await _send(
            event,
            f"⚠️ <b>Could not load the resume queue</b>\n\n{esc(exc.detail)}",
            menu_keyboard(await _menu_counts(api)),
        )
        return

    if item is None:
        await _send(
            event, render_queue_empty(), menu_keyboard(await _menu_counts(api))
        )
        return

    token = tokens.put(event.from_user.id, item)
    await _send(
        event,
        render_queue_item(item, index, total, _queue_counts(items)),
        queue_keyboard(item, index, total, token),
    )


async def _download(
    callback: CallbackQuery,
    api: JobbyAPI,
    token: str,
    item: dict[str, Any],
) -> None:
    if item.get("status") != "ready":
        await _toast(callback, "The resume is not ready yet. Tap Refresh.", alert=True)
        return
    try:
        content, header_name = await api.resume_file(item["job_id"])
    except APIError as exc:
        await _toast(callback, f"⚠️ {exc.detail}", alert=True)
        return

    name = item.get("file_name") or header_name or "tailored-resume.docx"
    await _toast(callback, "Sending the resume…")
    try:
        await callback.bot.send_document(
            chat_id=callback.from_user.id,
            document=BufferedInputFile(content, filename=str(name)),
            caption=render_document_caption(item, str(name)),
            reply_markup=document_keyboard(token, safe_url(item.get("url"))),
        )
    except TelegramBadRequest as exc:
        log.warning("could not send resume %s: %s", name, exc)
        await callback.bot.send_message(
            callback.from_user.id,
            f"⚠️ Could not send <code>{esc(name)}</code> in Telegram: {esc(exc.message)}",
        )


async def _queue_callback(
    callback: CallbackQuery,
    api: JobbyAPI,
    tokens: TokenMap,
    state: FSMContext,
    parts: list[str],
) -> None:
    action = parts[1] if len(parts) > 1 else ""
    user_id = callback.from_user.id

    if action == "s":
        await _toast(callback, "Refreshed.")
        await show_queue(callback, api, tokens, state, refresh=True)
        return
    if action == "n":
        await _toast(callback, "")
        await show_queue(callback, api, tokens, state, move=1)
        return
    if action == "p":
        await _toast(callback, "")
        await show_queue(callback, api, tokens, state, move=-1)
        return

    if action in {"d", "a", "t"}:
        token = parts[2]
        item = tokens.get(user_id, token)
        if not isinstance(item, dict) or not item.get("job_id"):
            await _toast(callback, "This button expired. Refresh the page.", alert=True)
            await show_queue(callback, api, tokens, state, refresh=True)
            return

        if action == "d":
            await _download(callback, api, token, item)
            return

        if action == "a":
            if item.get("status") != "ready":
                await _toast(callback, "Only a ready resume can be marked applied.", alert=True)
                return
            try:
                result = await api.mark_applied(item["job_id"])
            except APIError as exc:
                await _toast(callback, f"⚠️ {exc.detail}", alert=True)
                return
            if result.get("ok"):
                tokens.drop(user_id, token)
                await _toast(
                    callback,
                    "Applied. It is now on the Applied page on your PC.",
                )
                await show_queue(callback, api, tokens, state)
            else:
                await _toast(callback, "Could not mark it applied (it is not ready).", alert=True)
                await show_queue(callback, api, tokens, state, refresh=True)
            return

        # retry
        try:
            result = await api.retry(item["job_id"])
        except APIError as exc:
            await _toast(callback, f"⚠️ {exc.detail}", alert=True)
            return
        if result.get("ok"):
            await _toast(callback, "Retry queued.")
        else:
            await _toast(callback, "Could not retry (it is not in a failed state).", alert=True)
        await show_queue(callback, api, tokens, state, refresh=True)
        return

    await _toast(callback, "Unknown button.")


# -- commands and routing ---------------------------------------------------


@router.message(CommandStart())
async def cmd_start(message: Message, api: JobbyAPI) -> None:
    await show_menu(message, api)


@router.message(Command("menu"))
async def cmd_menu(message: Message, api: JobbyAPI) -> None:
    await show_menu(message, api)


@router.message(Command("review"))
async def cmd_review(message: Message, api: JobbyAPI, tokens: TokenMap) -> None:
    await show_review(message, api, tokens, 0)


@router.message(Command("resumes"))
async def cmd_resumes(
    message: Message, api: JobbyAPI, tokens: TokenMap, state: FSMContext
) -> None:
    await show_queue(message, api, tokens, state, refresh=True)


@router.message(Command("help"))
async def cmd_help(message: Message, api: JobbyAPI) -> None:
    await message.answer(
        render_help(),
        reply_markup=menu_keyboard(await _menu_counts(api)),
        link_preview_options=NO_PREVIEW,
    )


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(
        f"Your Telegram ID: <code>{message.from_user.id}</code>",
        link_preview_options=NO_PREVIEW,
    )


@router.callback_query()
async def on_callback(
    callback: CallbackQuery,
    api: JobbyAPI,
    tokens: TokenMap,
    state: FSMContext,
) -> None:
    data = callback.data or ""
    try:
        if data == "m":
            await _toast(callback, "")
            await show_menu(callback, api)
        elif data == "h":
            await _toast(callback, "")
            await _edit(
                callback,
                render_help(),
                menu_keyboard(await _menu_counts(api)),
            )
        elif data == "noop":
            await _toast(callback, "")
        elif data.startswith("rv:"):
            await _review_callback(callback, api, tokens, data.split(":"))
        elif data.startswith("q:"):
            await _queue_callback(callback, api, tokens, state, data.split(":"))
        else:
            await _toast(callback, "Unknown button.")
    except (IndexError, ValueError):
        await _toast(callback, "This button is malformed. Refresh the page.", alert=True)
    except APIError as exc:
        await _toast(callback, f"⚠️ {exc.detail}", alert=True)
    except TelegramBadRequest:
        log.exception("Telegram rejected an edit")
        await _toast(callback, "Telegram could not update this message. Send /menu.", alert=True)


@router.message(F.text)
async def any_text(message: Message, api: JobbyAPI) -> None:
    await show_menu(message, api)
