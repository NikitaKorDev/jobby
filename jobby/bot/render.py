"""Message text and inline keyboards for the Telegram bot.

Everything here is pure: no network, no Telegram calls. That keeps the wording
and the buttons easy to test without a bot token.
"""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import urlsplit

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

WORK_MODE_LABEL = {"remote": "Remote", "hybrid": "Hybrid", "office": "On-site"}


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def clip(value: Any, limit: int) -> str:
    text = str(value).strip()
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


def safe_url(value: Any) -> str | None:
    """Only http(s) links from listing data are rendered as links."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    return text if parts.scheme in {"http", "https"} and parts.netloc else None


def _link(url: str | None, display_limit: int = 400) -> str:
    if not url:
        return "🔗 No listing URL stored."
    # Keep the full href but bound the visible text, so a very long URL cannot
    # push a document caption past Telegram's 1024-character limit.
    shown = clip(url, display_limit)
    return f'🔗 <a href="{html.escape(url, quote=True)}">{esc(shown)}</a>'


def _count(counts: dict[str, Any], key: str) -> int:
    try:
        return int(counts.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _queue_total(counts: dict[str, Any]) -> int:
    return sum(_count(counts, key) for key in ("ready", "queued", "generating", "failed"))


def score_tier(chance: Any) -> str:
    try:
        value = int(chance)
    except (TypeError, ValueError):
        return "unscored"
    if value >= 80:
        return "strong fit"
    if value >= 60:
        return "good fit"
    if value >= 40:
        return "fair fit"
    return "low fit"


# -- page 1: review ---------------------------------------------------------


def render_listing(listing: dict[str, Any], offset: int, total: int) -> str:
    title = esc(clip(listing.get("title") or "Untitled listing", 160))
    company = esc(clip(listing.get("company") or "Unknown company", 120))

    meta = [company]
    if listing.get("city"):
        meta.append(esc(clip(listing["city"], 80)))
    if listing.get("work_mode"):
        mode = str(listing["work_mode"])
        meta.append(WORK_MODE_LABEL.get(mode, mode.capitalize()))
    if listing.get("seniority"):
        meta.append(esc(str(listing["seniority"]).capitalize()))
    if listing.get("board"):
        meta.append(esc(str(listing["board"])))

    chance = listing.get("chance")
    fit = "—" if chance is None else f"{esc(chance)}/100 · {score_tier(chance)}"

    blocks = [f"<b>{title}</b>\n" + " · ".join(meta), f"<b>Fit score</b>  {fit}"]

    if listing.get("role_summary"):
        blocks.append(esc(clip(listing["role_summary"], 500)))
    if listing.get("reasoning"):
        blocks.append("<b>Why it fits</b>\n" + esc(clip(listing["reasoning"], 800)))
    missing = listing.get("missing_required") or []
    if missing:
        blocks.append(
            "<b>Missing required</b>\n" + esc(clip(", ".join(str(item) for item in missing), 400))
        )

    blocks.append(_link(safe_url(listing.get("url"))))
    blocks.append(f"<b>{offset + 1} / {total}</b> · best fit first")
    return "\n\n".join(blocks)


def render_review_empty() -> str:
    return (
        "✅ <b>You're all caught up</b>\n\n"
        "No listings are waiting for review. Run the determinator batch on your PC "
        "to process new ones."
    )


def review_keyboard(
    offset: int, total: int, token: str, url: str | None
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="❌ Decline", callback_data=f"rv:r:{token}:{offset}"),
            InlineKeyboardButton(
                text="✅ Generate resume", callback_data=f"rv:a:{token}:{offset}"
            ),
        ]
    ]
    if url:
        rows.append([InlineKeyboardButton(text="🔗 Open listing", url=url)])
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️",
                callback_data=f"rv:s:{offset - 1}" if offset > 0 else "noop",
            ),
            InlineKeyboardButton(text=f"{offset + 1}/{total}", callback_data="noop"),
            InlineKeyboardButton(
                text="➡️",
                callback_data=f"rv:s:{offset + 1}" if offset < total - 1 else "noop",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Refresh", callback_data=f"rv:s:{offset}"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="m"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_confirm_decline(payload: dict[str, Any]) -> str:
    title = esc(clip(payload.get("title") or "Untitled listing", 160))
    company = esc(clip(payload.get("company") or "Unknown company", 120))
    return (
        "<b>Decline this listing?</b>\n\n"
        f"<b>{title}</b>\n{company}\n\n"
        "Its stored data is deleted and it won't be shown again."
    )


def confirm_decline_keyboard(token: str, offset: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Yes, decline", callback_data=f"rv:ry:{token}:{offset}"
                ),
                InlineKeyboardButton(text="Cancel", callback_data=f"rv:s:{offset}"),
            ]
        ]
    )


def render_confirm_force(payload: dict[str, Any], detail: str) -> str:
    title = esc(clip(payload.get("title") or "Untitled listing", 160))
    company = esc(clip(payload.get("company") or "Unknown company", 120))
    return (
        "<b>Couldn't confirm the listing is online</b>\n\n"
        f"<b>{title}</b>\n{company}\n\n"
        f"{esc(clip(detail or 'The online check was inconclusive.', 500))}\n\n"
        "Generate the tailored resume anyway?"
    )


def confirm_force_keyboard(token: str, offset: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Generate anyway", callback_data=f"rv:af:{token}:{offset}"
                ),
                InlineKeyboardButton(text="Cancel", callback_data=f"rv:s:{offset}"),
            ]
        ]
    )


# -- page 2: resume queue ---------------------------------------------------


def render_queue_item(
    item: dict[str, Any], index: int, total: int, counts: dict[str, Any]
) -> str:
    title = esc(clip(item.get("title") or "Untitled listing", 160))
    company = esc(clip(item.get("company") or "Unknown company", 120))
    status = str(item.get("status") or "unknown")

    status_line = {
        "ready": "✅ <b>Ready to send</b>",
        "generating": "✍️ <b>Generating…</b>",
        "queued": "⏳ <b>Queued</b>",
        "failed": "⚠️ <b>Failed</b>",
    }.get(status, f"❔ <b>{esc(status.capitalize())}</b>")

    blocks = [f"<b>{title}</b>\n{company}", status_line]

    if status == "ready":
        if item.get("file_name"):
            blocks.append(f"📄 <code>{esc(clip(item['file_name'], 160))}</code>")
        blocks.append(
            "Download the DOCX below, attach it on the listing page, then tap "
            "<b>Mark applied</b>."
        )
    elif status in {"queued", "generating"}:
        blocks.append(
            "The resume is being written on your PC. This can take a few minutes; "
            "tap <b>Refresh</b> to check."
        )
    elif status == "failed":
        blocks.append(
            "<b>Error</b>\n" + esc(clip(item.get("error") or "Generation failed (no error message).", 600))
        )
        blocks.append("Tap <b>Retry</b> to queue it again.")

    attempts = item.get("attempts")
    if attempts and int(attempts) > 1:
        blocks.append(f"Attempt {esc(attempts)}")

    blocks.append(_link(safe_url(item.get("url"))))

    ready = _count(counts, "ready")
    active = _count(counts, "queued") + _count(counts, "generating")
    failed = _count(counts, "failed")
    blocks.append(
        f"<b>{index + 1} / {total}</b> · ✅ {ready} ready · ⏳ {active} in progress · ⚠️ {failed} failed"
    )
    return "\n\n".join(blocks)


def render_queue_empty() -> str:
    return (
        "📄 <b>No resumes in the queue</b>\n\n"
        "Tap <b>Generate resume</b> on a listing in Review to queue a tailored DOCX."
    )


def queue_keyboard(
    item: dict[str, Any], index: int, total: int, token: str
) -> InlineKeyboardMarkup:
    status = str(item.get("status") or "")
    url = safe_url(item.get("url"))
    rows: list[list[InlineKeyboardButton]] = []

    if status == "ready":
        rows.append(
            [InlineKeyboardButton(text="⬇️ Download resume", callback_data=f"q:d:{token}")]
        )
    if url:
        rows.append([InlineKeyboardButton(text="🔗 Open listing", url=url)])
    if status == "ready":
        rows.append(
            [InlineKeyboardButton(text="✅ Mark applied", callback_data=f"q:a:{token}")]
        )
    if status == "failed":
        rows.append([InlineKeyboardButton(text="🔁 Retry", callback_data=f"q:t:{token}")])

    rows.append(
        [
            InlineKeyboardButton(text="⬅️", callback_data="q:p" if index > 0 else "noop"),
            InlineKeyboardButton(text=f"{index + 1}/{total}", callback_data="noop"),
            InlineKeyboardButton(
                text="➡️", callback_data="q:n" if index < total - 1 else "noop"
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Refresh", callback_data="q:s"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="m"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def document_keyboard(token: str, url: str | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if url:
        rows.append([InlineKeyboardButton(text="🔗 Open listing", url=url)])
    rows.append(
        [InlineKeyboardButton(text="✅ Mark applied", callback_data=f"q:a:{token}")]
    )
    rows.append(
        [
            InlineKeyboardButton(text="📄 Resumes", callback_data="q:s"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="m"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_document_caption(item: dict[str, Any], file_name: str) -> str:
    title = esc(clip(item.get("title") or "Untitled listing", 160))
    company = esc(clip(item.get("company") or "Unknown company", 120))
    lines = [
        f"📄 <b>{esc(clip(file_name, 160))}</b>",
        f"{title} — {company}",
        "Attach this DOCX on the listing page, then tap <b>Mark applied</b>.",
    ]
    url = safe_url(item.get("url"))
    if url:
        lines.append(_link(url))
    return "\n\n".join(lines)


# -- menu and help ----------------------------------------------------------


def render_menu(counts: dict[str, Any], error: str | None = None) -> str:
    review = _count(counts, "worth_it_yes")
    ready = _count(counts, "ready")
    active = _count(counts, "queued") + _count(counts, "generating")
    failed = _count(counts, "failed")

    blocks = [
        "<b>Jobby</b>",
        "Your PC does the work; this bot is the remote control.",
    ]
    if error:
        blocks.append(f"⚠️ {esc(clip(error, 400))}")
    blocks.append(
        f"📋 <b>To review:</b> {review}\n"
        f"✅ <b>Resumes ready:</b> {ready}\n"
        f"⏳ <b>In progress:</b> {active}\n"
        f"⚠️ <b>Failed:</b> {failed}"
    )
    blocks.append("Pick a page:")
    return "\n\n".join(blocks)


def menu_keyboard(counts: dict[str, Any]) -> InlineKeyboardMarkup:
    review = _count(counts, "worth_it_yes")
    queue = _queue_total(counts)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📋 Review listings ({review})", callback_data="rv:s:0")],
            [InlineKeyboardButton(text=f"📄 Resumes ({queue})", callback_data="q:s")],
            [
                InlineKeyboardButton(text="🔄 Refresh", callback_data="m"),
                InlineKeyboardButton(text="❓ Help", callback_data="h"),
            ],
        ]
    )


def render_help() -> str:
    return (
        "<b>Jobby bot</b>\n\n"
        "📋 <b>Review</b> — one listing at a time. <b>Generate resume</b> queues a "
        "tailored DOCX; <b>Decline</b> removes the listing. The listing link is in "
        "every message.\n\n"
        "📄 <b>Resumes</b> — one queue item at a time. When it is ready, download the "
        "DOCX, attach it on the listing page, then <b>Mark applied</b>. Failed "
        "entries can be retried.\n\n"
        "The Applications status page is intentionally not here. Outcomes stay on "
        "your PC; marking a listing applied moves it to that page there.\n\n"
        "Commands: /review · /resumes · /menu · /id"
    )


def render_unauthorized(user_id: int) -> str:
    return (
        "<b>Not authorized</b>\n\n"
        f"Your Telegram ID is <code>{int(user_id)}</code>.\n"
        "Add it to <code>JOBBY_TELEGRAM_ALLOWED_IDS</code> (or "
        "<code>telegram.allowed_user_ids</code> in <code>config/jobby.yaml</code>) "
        "and restart the bot."
    )
