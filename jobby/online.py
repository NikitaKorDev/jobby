"""Is a listing still online? ("Apply" check.)

``check_online`` makes one short GET and answers:

* ``gone``          the board says the offer no longer exists or has expired
* ``online``        HTTP 200 and no expiry signal
* ``inconclusive``  anything else: timeouts, blocks (403/429), server errors,
                    bot challenges, unexpected redirects, pages we cannot read

Never guess "gone": a false "gone" deletes the listing, a false "inconclusive"
only costs one extra click.

Board behaviour, verified against live pages on 2026-11-18:

justjoin.it
    Removed offers answer 404. Live offers embed the offer JSON once, with
    ``"isOfferActive":true`` and ``"expiredAt":"<ISO>"``; JSON-LD JobPosting
    carries ``validThrough``. (All 25 oldest current offers were active.)
nofluffjobs.com
    Unknown slugs answer 404. Expired offers still answer 200: recently expired
    ones show the offer with a "Pracodawca nie przyjmuje już aplikacji" banner,
    older ones render a category listing page at the same URL. In both cases
    the Angular state (``<script id="serverApp-state">``) has a key
    ``/posting/<slug>?...`` whose ``status`` is ``EXPIRED`` (``PUBLISHED`` when
    live, with ``expiresAt``).
bulldogjob.pl
    Unknown ids answer 404; unknown id+slug combinations redirect (308) to the
    ``/companies/jobs`` listing. Ended offers answer 200, ``__NEXT_DATA__``
    has ``data.job.endsAt`` in the past and the page renders
    ``<span ...>Oferta zakończona</span>``.
olx.pl
    Live job ads embed ``\\"status\\":\\"active\\"``; unknown ids answer 200
    with an empty shell page (no title), which is reported as inconclusive.

Every board page also contains i18n bundles with words like "expired",
"wygasła", "not found" or "captcha", so plain keyword search is useless; the
checks below read structured fields or rendered elements only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit

import httpx

Verdict = Literal["online", "gone", "inconclusive"]

ONLINE: Verdict = "online"
GONE: Verdict = "gone"
INCONCLUSIVE: Verdict = "inconclusive"

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; Jobby/0.1; +local)"

# A date-based expiry must be at least this old before it counts, so time-zone
# slop or an offer that expires "today" is not reported as gone.
EXPIRY_GRACE = timedelta(hours=12)

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_LD_JSON_RE = re.compile(
    r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.I | re.S
)
_CHALLENGE_TITLES = (
    "just a moment",
    "attention required",
    "access denied",
    "are you a robot",
    "verify you are human",
    "security check",
    "ddos-guard",
)


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _board(url: str) -> str | None:
    host = _host(url)
    for suffix, board in (
        ("justjoin.it", "justjoin"),
        ("nofluffjobs.com", "nofluff"),
        ("bulldogjob.pl", "bulldog"),
        ("olx.pl", "olx"),
    ):
        if host == suffix or host.endswith("." + suffix):
            return board
    return None


def _parse_dt(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python accepts at most 6 fractional digits; some boards send 7.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _expired(value: str | None, now: datetime) -> bool:
    parsed = _parse_dt(value) if value else None
    return parsed is not None and parsed < now - EXPIRY_GRACE


def _title(html: str) -> str:
    match = _TITLE_RE.search(html)
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _is_challenge(response: httpx.Response, html: str) -> bool:
    if response.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    title = _title(html).lower()
    if any(marker in title for marker in _CHALLENGE_TITLES):
        return True
    lowered = html[:20000].lower()
    return "/cdn-cgi/challenge-platform/" in lowered and "<form" in lowered and len(html) < 60000


def _ld_valid_through(html: str) -> str | None:
    """validThrough of the page's JSON-LD JobPosting, if any."""
    for match in _LD_JSON_RE.finditer(html):
        try:
            data = json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                value = item.get("validThrough")
                if isinstance(value, str):
                    return value
    return None


# -- board-specific readers ------------------------------------------------
# Each returns (verdict, detail) when it found a decisive signal, else None.

def _justjoin(response: httpx.Response, html: str, now: datetime) -> tuple[Verdict, str] | None:
    if not urlsplit(str(response.url)).path.startswith("/job-offer/"):
        return GONE, "justjoin.it redirected away from the offer page"
    # The offer JSON is embedded once, inside an escaped JS string.
    active = re.search(r'isOfferActive\\*"\s*:\s*(true|false)', html)
    if active:
        if active.group(1) == "false":
            return GONE, "justjoin.it marks the offer as inactive"
        expired_at = re.search(r'expiredAt\\*"\s*:\s*\\*"([^"\\]+)', html)
        return ONLINE, "justjoin.it offer is active" + (
            f" (expires {expired_at.group(1)[:10]})" if expired_at else ""
        )
    expired_at = re.search(r'expiredAt\\*"\s*:\s*\\*"([^"\\]+)', html)
    if expired_at and _expired(expired_at.group(1), now):
        return GONE, f"justjoin.it offer expired on {expired_at.group(1)[:10]}"
    return None


def _nofluff_posting_state(html: str) -> dict | None:
    match = re.search(r'<script[^>]+id="serverApp-state"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        return None
    try:
        state = json.loads(match.group(1))
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    for key, value in state.items():
        if isinstance(key, str) and key.startswith("/posting/") and isinstance(value, dict):
            return value
    return None


def _nofluff(response: httpx.Response, html: str, now: datetime) -> tuple[Verdict, str] | None:
    if "/job/" not in urlsplit(str(response.url)).path:
        return GONE, "nofluffjobs.com redirected away from the offer page"
    posting = _nofluff_posting_state(html)
    if posting is not None:
        status = str(posting.get("status") or "").upper()
        if status == "PUBLISHED":
            expires = posting.get("expiresAt")
            if isinstance(expires, str) and _expired(expires, now):
                return GONE, f"nofluffjobs.com offer expired on {expires[:10]}"
            return ONLINE, "nofluffjobs.com offer is published"
        if status in {"EXPIRED", "CLOSED", "ARCHIVED", "DELETED", "UNPUBLISHED", "REMOVED"}:
            return GONE, f"nofluffjobs.com reports the offer as {status.lower()}"
        if status:
            return INCONCLUSIVE, f"nofluffjobs.com reports an unknown offer status {status!r}"
    # Rendered expired-offer banner (not the i18n bundle copy, which is in JSON).
    if re.search(r">\s*Pracodawca nie przyjmuje już aplikacji", html):
        return GONE, "nofluffjobs.com shows the offer as expired"
    return None


def _bulldog(response: httpx.Response, html: str, now: datetime) -> tuple[Verdict, str] | None:
    path = urlsplit(str(response.url)).path.rstrip("/")
    if not re.match(r"^/companies/jobs/\d+", path):
        return GONE, "bulldogjob.pl redirected to the job list (offer no longer exists)"
    if re.search(r"<span[^>]*>\s*Oferta zakończona\s*</span>", html):
        return GONE, "bulldogjob.pl shows 'Oferta zakończona' (offer ended)"
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if match:
        try:
            job = json.loads(match.group(1))["props"]["pageProps"]["data"]["job"]
        except (json.JSONDecodeError, ValueError, KeyError, TypeError):
            job = None
        if isinstance(job, dict):
            ends = job.get("endsAt")
            if isinstance(ends, str) and _expired(ends, now):
                return GONE, f"bulldogjob.pl offer ended on {ends[:10]}"
            state = str(job.get("state") or "").lower()
            if state and state != "published":
                return INCONCLUSIVE, f"bulldogjob.pl reports offer state {state!r}"
            if state == "published":
                return ONLINE, "bulldogjob.pl offer is published"
    return None


def _olx(response: httpx.Response, html: str, now: datetime) -> tuple[Verdict, str] | None:
    statuses = set(re.findall(r'\\*"status\\*"\s*:\s*\\*"([a-z_]+)', html))
    if "active" in statuses:
        return ONLINE, "olx.pl ad is active"
    gone = statuses & {"removed_by_user", "removed_by_moderator", "outdated", "disabled", "expired", "limited"}
    if gone:
        return GONE, f"olx.pl reports the ad as {sorted(gone)[0]}"
    if not _title(html):
        return INCONCLUSIVE, "olx.pl returned a page without an ad"
    return None


_BOARD_READERS = {
    "justjoin": _justjoin,
    "nofluff": _nofluff,
    "bulldog": _bulldog,
    "olx": _olx,
}


def classify(response: httpx.Response, *, original_url: str, now: datetime | None = None) -> tuple[Verdict, str]:
    """Decide from one (final, redirects already followed) response."""
    now = now or datetime.now(timezone.utc)
    status = response.status_code
    if status in (404, 410):
        return GONE, f"the page answers HTTP {status}"
    if status in (401, 403, 429):
        return INCONCLUSIVE, f"the site blocked the check (HTTP {status})"
    if status >= 500:
        return INCONCLUSIVE, f"the site had a server error (HTTP {status})"
    if status != 200:
        return INCONCLUSIVE, f"unexpected HTTP {status}"

    content_type = response.headers.get("content-type", "").lower()
    if content_type and "html" not in content_type:
        return INCONCLUSIVE, f"unexpected content type {content_type.split(';')[0]}"
    try:
        html = response.text
    except (UnicodeDecodeError, LookupError):
        return INCONCLUSIVE, "the page could not be decoded"
    if _is_challenge(response, html):
        return INCONCLUSIVE, "the site answered with a bot check / captcha page"

    board = _board(original_url) or _board(str(response.url))
    if board is not None:
        if _board(str(response.url)) != board:
            return INCONCLUSIVE, f"the offer redirected to another site ({_host(str(response.url))})"
        decision = _BOARD_READERS[board](response, html, now)
        if decision is not None:
            return decision
    else:
        final = urlsplit(str(response.url))
        original = urlsplit(original_url)
        if response.history and final.path.rstrip("/") != original.path.rstrip("/"):
            if final.path in ("", "/"):
                return GONE, "the offer redirected to the site's home page"
            return INCONCLUSIVE, f"the offer redirected to {final.path}"

    valid_through = _ld_valid_through(html)
    if valid_through and _expired(valid_through, now):
        return GONE, f"the posting expired on {valid_through[:10]}"
    return ONLINE, "the page is up and shows no sign of expiry"


def check_online(
    url: str,
    *,
    timeout_s: float = 4.0,
    user_agent: str = DEFAULT_USER_AGENT,
    transport: httpx.BaseTransport | None = None,
    now: datetime | None = None,
) -> tuple[Verdict, str]:
    """One short GET (redirects followed). Never raises for network problems."""
    if not url or urlsplit(url).scheme not in ("http", "https"):
        return INCONCLUSIVE, "the listing has no usable URL"
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "pl,en;q=0.8",
    }
    try:
        with httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=True,
            max_redirects=5,
            transport=transport,
        ) as client:
            response = client.get(url)
    except httpx.TimeoutException:
        return INCONCLUSIVE, f"the site did not answer within {timeout_s:g} s"
    except httpx.TooManyRedirects:
        return INCONCLUSIVE, "too many redirects"
    except httpx.HTTPError as exc:
        return INCONCLUSIVE, f"the check failed: {type(exc).__name__}"
    return classify(response, original_url=url, now=now)
