from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from jobby.bot.client import APIError, JobbyAPI
from jobby.bot.handlers import router
from jobby.bot.middleware import AllowlistMiddleware
from jobby.bot.render import (
    menu_keyboard,
    queue_keyboard,
    render_confirm_decline,
    render_document_caption,
    render_help,
    render_listing,
    render_menu,
    render_queue_item,
    render_review_empty,
    render_unauthorized,
    review_keyboard,
    safe_url,
)
from jobby.bot.tokens import TokenMap
from jobby.config import ConfigError, load_config
from jobby.bot.runner import build_bot_app


def _listing(**overrides):
    data = {
        "job_id": "justjoin:https://justjoin.it/offers/x",
        "title": "Python & <Dev>",
        "company": "Acme",
        "board": "justjoin",
        "url": "https://justjoin.it/offers/x?a=1&b=2",
        "city": "Warszawa",
        "work_mode": "remote",
        "seniority": "junior",
        "chance": 82,
        "reasoning": "Matches the Python stack.",
        "role_summary": "Build Python APIs on PostgreSQL.",
        "missing_required": ["Kubernetes"],
        "processed_at": "2026-11-22T10:00:00+00:00",
    }
    data.update(overrides)
    return data


# -- tokens -------------------------------------------------------------------


def test_token_map_is_per_user_and_drops():
    tokens = TokenMap()
    token = tokens.put(1, {"job_id": "a"})
    assert tokens.get(1, token) == {"job_id": "a"}
    assert tokens.get(2, token) is None
    tokens.drop(1, token)
    assert tokens.get(1, token) is None


def test_token_map_is_bounded():
    tokens = TokenMap(per_user=3)
    issued = [tokens.put(1, index) for index in range(5)]
    assert tokens.get(1, issued[0]) is None
    assert tokens.get(1, issued[-1]) == 4
    assert len([issued[-1], issued[-2], issued[-3]]) == 3


# -- page 1 rendering ---------------------------------------------------------


def test_render_listing_has_link_position_and_escaped_text():
    text = render_listing(_listing(), 2, 10)
    assert "Python &amp; &lt;Dev&gt;" in text
    assert 'href="https://justjoin.it/offers/x?a=1&amp;b=2"' in text
    assert "3 / 10" in text
    assert "strong fit" in text
    assert "Kubernetes" in text
    assert "Warszawa" in text
    assert "Remote" in text
    assert len(text) < 4096


def test_render_listing_clips_long_model_text():
    text = render_listing(_listing(reasoning="x" * 5000), 0, 1)
    assert "…" in text
    assert len(text) < 4096


def test_render_listing_without_url_says_so():
    text = render_listing(_listing(url=None), 0, 1)
    assert "No listing URL stored" in text


def test_render_review_empty_and_help():
    assert "caught up" in render_review_empty()
    help_text = render_help()
    assert "Applications status page" in help_text
    assert "/review" in help_text and "/resumes" in help_text


def test_review_keyboard_actions_and_navigation():
    keyboard = review_keyboard(0, 3, "tok", "https://example.com")
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "rv:a:tok:0" in callbacks
    assert "rv:r:tok:0" in callbacks
    assert "rv:s:1" in callbacks
    assert "noop" in callbacks  # no previous page at offset 0
    urls = [button.url for row in keyboard.inline_keyboard for button in row if button.url]
    assert urls == ["https://example.com"]


def test_confirm_decline_names_the_listing():
    text = render_confirm_decline(_listing())
    assert "Decline this listing" in text
    assert "Python &amp; &lt;Dev&gt;" in text
    assert "Acme" in text


def test_safe_url_allows_only_http_and_https():
    assert safe_url("https://example.com/x") == "https://example.com/x"
    assert safe_url("http://example.com") == "http://example.com"
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("ftp://example.com/x") is None
    assert safe_url("/relative") is None
    assert safe_url(None) is None


# -- page 2 rendering ---------------------------------------------------------


def test_render_queue_ready_item():
    item = {
        "job_id": "a",
        "status": "ready",
        "title": "Dev",
        "company": "Acme",
        "url": "https://example.com/job",
        "file_name": "Acme - Dev.docx",
        "error": None,
        "attempts": 1,
    }
    text = render_queue_item(item, 0, 3, {"ready": 2, "queued": 1, "generating": 1, "failed": 0})
    assert "Ready to send" in text
    assert "Acme - Dev.docx" in text
    assert "Download the DOCX" in text
    assert "2 ready" in text and "2 in progress" in text
    assert "1 / 3" in text

    keyboard = queue_keyboard(item, 0, 3, "tok")
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "q:d:tok" in callbacks
    assert "q:a:tok" in callbacks
    assert "q:s" in callbacks


def test_render_queue_failed_item_has_error_and_retry():
    item = {
        "job_id": "a",
        "status": "failed",
        "title": "Dev",
        "company": "Acme",
        "url": None,
        "file_name": None,
        "error": "RuntimeError: boom",
        "attempts": 2,
    }
    text = render_queue_item(item, 0, 1, {"ready": 0, "queued": 0, "generating": 0, "failed": 1})
    assert "RuntimeError: boom" in text
    assert "Attempt 2" in text
    assert "Retry" in text

    keyboard = queue_keyboard(item, 0, 1, "tok")
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "q:t:tok" in callbacks
    assert "q:d:tok" not in callbacks


def test_menu_keyboard_counts_and_text():
    counts = {"worth_it_yes": 4, "ready": 2, "queued": 1, "generating": 1, "failed": 1}
    text = render_menu(counts)
    assert "To review:</b> 4" in text
    assert "Resumes ready:</b> 2" in text

    keyboard = menu_keyboard(counts)
    labels = [button.text for row in keyboard.inline_keyboard for button in row]
    assert "📋 Review listings (4)" in labels
    assert "📄 Resumes (5)" in labels


def test_render_unauthorized_shows_the_id():
    assert "123456" in render_unauthorized(123456)


def test_document_caption_clips_a_very_long_url():
    item = _listing(url="https://example.com/" + "x" * 3000)
    caption = render_document_caption(item, "resume.docx")
    visible = re.sub(r"<[^>]+>", "", caption)
    assert len(visible) < 1024
    assert "…" in caption
    assert 'href="https://example.com/xxxx' in caption


# -- API client ---------------------------------------------------------------


def _run(coro):
    return asyncio.run(coro)


def test_api_apply_encodes_the_job_id_and_sends_force():
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"result": "queued", "detail": "ok"})

    async def call():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        api = JobbyAPI("http://test/api", client=client)
        try:
            return await api.apply("justjoin:https://justjoin.it/offers/x", force=True)
        finally:
            await client.aclose()

    assert _run(call())["result"] == "queued"
    assert "/listings/justjoin%3Ahttps%3A%2F%2Fjustjoin.it%2Foffers%2Fx/apply" in str(seen["url"])
    assert seen["body"] == {"force": True}


def test_api_resume_file_reads_the_filename():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"PK fake docx",
            headers={"content-disposition": 'attachment; filename="Acme - Dev.docx"'},
        )

    async def call():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        api = JobbyAPI("http://test/api", client=client)
        try:
            return await api.resume_file("a")
        finally:
            await client.aclose()

    content, name = _run(call())
    assert content == b"PK fake docx"
    assert name == "Acme - Dev.docx"


def test_api_error_surfaces_the_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "listing is queued"})

    async def call():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        api = JobbyAPI("http://test/api", client=client)
        try:
            await api.reject("a")
        finally:
            await client.aclose()

    with pytest.raises(APIError) as excinfo:
        _run(call())
    assert excinfo.value.status == 409
    assert "queued" in excinfo.value.detail


def test_api_unreachable_is_reported_as_status_zero():
    async def call():
        client = httpx.AsyncClient(transport=httpx.MockTransport(_raise_connect_error))
        api = JobbyAPI("http://test/api", client=client)
        try:
            await api.stats()
        finally:
            await client.aclose()

    with pytest.raises(APIError) as excinfo:
        _run(call())
    assert excinfo.value.status == 0
    assert "Cannot reach" in excinfo.value.detail


def _raise_connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("nope", request=request)


# -- configuration ------------------------------------------------------------


def _write_config(tmp_path: Path, extra: str = "") -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "jobby.yaml"
    path.write_text(
        f"""
source:
  mode: duckdb
  path: {tmp_path / 'missing.duckdb'}
storage:
  sqlite: {tmp_path / 'jobby.sqlite3'}
resume:
  source_path: {tmp_path / 'resume.docx'}
{extra}
""",
        encoding="utf-8",
    )
    return path


def test_config_reads_telegram_allowlist_and_token_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBBY_TELEGRAM_TOKEN", "123:abc")
    monkeypatch.setenv("JOBBY_TELEGRAM_ALLOWED_IDS", "111, 222")
    cfg = load_config(_write_config(tmp_path))
    assert cfg.telegram.token == "123:abc"
    assert cfg.telegram.allowed_user_ids == (111, 222)
    assert cfg.telegram.api_url == "http://127.0.0.1:8000/api"
    assert cfg.telegram.enabled is True


def test_config_telegram_section_and_enabled_flag(tmp_path):
    cfg = load_config(
        _write_config(
            tmp_path,
            "telegram:\n  enabled: false\n  allowed_user_ids: [5, 6]\n  api_url: http://bot.local/api\n",
        )
    )
    assert cfg.telegram.enabled is False
    assert cfg.telegram.allowed_user_ids == (5, 6)
    assert cfg.telegram.api_url == "http://bot.local/api"


def test_config_rejects_a_bad_telegram_id(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write_config(tmp_path, "telegram:\n  allowed_user_ids: [not-a-number]\n"))


def test_build_bot_app_requires_a_token(cfg):
    with pytest.raises(ConfigError):
        build_bot_app(cfg)


# -- handler integration (fake Telegram session, fake API) --------------------

USER = User(id=42, is_bot=False, first_name="Test")
STRANGER = User(id=99, is_bot=False, first_name="Stranger")
CHAT = Chat(id=42, type="private")


def _message(text: str | None = None, *, user: User = USER) -> Message:
    return Message(
        message_id=1, date=datetime.now(), chat=CHAT, from_user=user, text=text
    )


def _callback(data: str, *, user: User = USER) -> CallbackQuery:
    return CallbackQuery(
        id="cb", from_user=user, chat_instance="chat", data=data, message=_message("old")
    )


def _buttons(method) -> list[str]:
    keyboard = getattr(method, "reply_markup", None)
    if keyboard is None:
        return []
    return [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]


class _FakeSession(BaseSession):
    """Records Telegram methods and answers with plausible objects."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = []

    async def close(self) -> None:
        return None

    async def stream_content(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        yield b""

    async def make_request(self, bot, method, timeout=None):  # type: ignore[no-untyped-def]
        self.calls.append(method)
        name = type(method).__name__
        if name in {"SendMessage", "EditMessageText"}:
            return _message(getattr(method, "text", None))
        if name == "SendDocument":
            return _message(None)
        return True


class _FakeAPI:
    """Same surface as JobbyAPI, backed by in-memory lists."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.listings_data = [_listing()]
        self.queue_data = [
            {
                "job_id": _listing()["job_id"],
                "status": "ready",
                "company": "Acme",
                "title": "Python & <Dev>",
                "url": "https://justjoin.it/offers/x?a=1&b=2",
                "file_name": "Acme - Dev.docx",
                "error": None,
                "attempts": 1,
                "updated_at": "2026-11-22T10:00:00+00:00",
            }
        ]

    async def stats(self):
        return {
            "counts": {
                "worth_it_yes": len(self.listings_data),
                "ready": sum(1 for item in self.queue_data if item["status"] == "ready"),
                "queued": 0,
                "generating": 0,
                "failed": 0,
            }
        }

    async def listings(self, limit: int = 1, offset: int = 0):
        self.calls.append(("listings", offset))
        return {
            "items": self.listings_data[offset : offset + limit],
            "total": len(self.listings_data),
        }

    async def queue(self):
        self.calls.append(("queue",))
        return {"items": list(self.queue_data)}

    async def apply(self, job_id: str, *, force: bool = False):
        self.calls.append(("apply", job_id, force))
        self.listings_data = [x for x in self.listings_data if x["job_id"] != job_id]
        return {"result": "queued", "detail": "ok"}

    async def reject(self, job_id: str):
        self.calls.append(("reject", job_id))
        self.listings_data = [x for x in self.listings_data if x["job_id"] != job_id]
        return {"ok": True}

    async def retry(self, job_id: str):
        self.calls.append(("retry", job_id))
        return {"ok": True}

    async def resume_file(self, job_id: str):
        self.calls.append(("file", job_id))
        return b"PK fake docx", "Acme - Dev.docx"

    async def mark_applied(self, job_id: str):
        self.calls.append(("applied", job_id))
        self.queue_data = [x for x in self.queue_data if x["job_id"] != job_id]
        return {"ok": True}


_DP: Dispatcher | None = None


async def _bot(api: _FakeAPI):
    global _DP
    session = _FakeSession()
    bot = Bot(token="42:TEST", session=session)
    if _DP is None:
        _DP = Dispatcher()
        _DP.include_router(router)
        allowlist = AllowlistMiddleware((42,))
        _DP.message.middleware(allowlist)
        _DP.callback_query.middleware(allowlist)
    return session, bot, _DP, TokenMap()


async def _send_update(dp, bot, api, tokens, update_id, *, message=None, callback=None):
    await dp.feed_update(
        bot,
        Update(update_id=update_id, message=message, callback_query=callback),
        api=api,
        tokens=tokens,
    )


def test_handlers_review_shows_link_and_queues_a_resume():
    async def scenario() -> None:
        api = _FakeAPI()
        session, bot, dp, tokens = await _bot(api)
        try:
            await _send_update(
                dp, bot, api, tokens, 1, message=_message("/review")
            )
            review = session.calls[-1]
            assert "Python &amp; &lt;Dev&gt;" in review.text
            assert "href=\"https://justjoin.it/offers/x?a=1&amp;b=2\"" in review.text
            assert "1 / 1" in review.text

            apply_cb = next(c for c in _buttons(review) if c.startswith("rv:a:"))
            await _send_update(
                dp, bot, api, tokens, 2, callback=_callback(apply_cb)
            )
            assert ("apply", _listing()["job_id"], False) in api.calls
            assert "caught up" in session.calls[-1].text
        finally:
            await bot.session.close()

    _run(scenario())


def test_handlers_decline_asks_for_confirmation_first():
    async def scenario() -> None:
        api = _FakeAPI()
        session, bot, dp, tokens = await _bot(api)
        try:
            await _send_update(
                dp, bot, api, tokens, 1, message=_message("/review")
            )
            decline_cb = next(c for c in _buttons(session.calls[-1]) if c.startswith("rv:r:"))
            await _send_update(
                dp, bot, api, tokens, 2, callback=_callback(decline_cb)
            )
            confirm = session.calls[-1]
            assert "Decline this listing?" in confirm.text
            assert not [c for c in api.calls if c[0] == "reject"]

            yes_cb = next(c for c in _buttons(confirm) if c.startswith("rv:ry:"))
            await _send_update(dp, bot, api, tokens, 3, callback=_callback(yes_cb))
            assert ("reject", _listing()["job_id"]) in api.calls
            assert "caught up" in session.calls[-1].text
        finally:
            await bot.session.close()

    _run(scenario())


def test_handlers_resume_download_then_mark_applied():
    async def scenario() -> None:
        api = _FakeAPI()
        session, bot, dp, tokens = await _bot(api)
        try:
            await _send_update(
                dp, bot, api, tokens, 1, message=_message("/resumes")
            )
            queue_msg = session.calls[-1]
            assert "Ready to send" in queue_msg.text
            assert "1 ready" in queue_msg.text

            download_cb = next(c for c in _buttons(queue_msg) if c.startswith("q:d:"))
            await _send_update(
                dp, bot, api, tokens, 2, callback=_callback(download_cb)
            )
            document = session.calls[-1]
            assert type(document).__name__ == "SendDocument"
            assert "Acme - Dev.docx" in document.caption
            assert "justjoin.it/offers/x" in document.caption
            assert ("file", _listing()["job_id"]) in api.calls

            applied_cb = next(c for c in _buttons(document) if c.startswith("q:a:"))
            await _send_update(
                dp, bot, api, tokens, 3, callback=_callback(applied_cb)
            )
            assert ("applied", _listing()["job_id"]) in api.calls
            assert "No resumes in the queue" in session.calls[-1].text
        finally:
            await bot.session.close()

    _run(scenario())


def test_handlers_reject_unauthorized_users_with_their_id():
    async def scenario() -> None:
        api = _FakeAPI()
        session, bot, dp, tokens = await _bot(api)
        try:
            await _send_update(
                dp, bot, api, tokens, 1, message=_message("/start", user=STRANGER)
            )
            assert "Not authorized" in session.calls[-1].text
            assert "<code>99</code>" in session.calls[-1].text
            assert api.calls == []
        finally:
            await bot.session.close()

    _run(scenario())
