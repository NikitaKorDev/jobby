"""check_online against httpx.MockTransport (no network).

The HTML snippets mimic the structures observed on the live boards on
2026-11-18 (see jobby/online.py), not copies of real pages.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from jobby.online import check_online

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)

# Every board ships i18n bundles full of "expired"/"not found" words; a live
# page must not be misread because of them.
I18N_NOISE = (
    '<script>self.__next_f.push([1,"{\\"errorTitle\\":\\"Link has expired\\",'
    '\\"404ErrorText\\":\\"Oops! Page not found.\\",\\"OFFER_EXPIRED\\":\\"Oferta jest już nieaktualna\\",'
    '\\"expired\\":\\"Oferta zakończona\\",\\"BANNER_TEXT\\":\\"Pracodawca nie przyjmuje już aplikacji\\",'
    '\\"cloudflareBotCheckOnApply\\":true,\\"captcha\\":\\"reCAPTCHA\\"}"])</script>'
)


def page(body: str, title: str = "Offer") -> str:
    return f"<html><head><title>{title}</title></head><body>{body}{I18N_NOISE}</body></html>"


def run(url: str, handler) -> tuple[str, str]:
    return check_online(url, timeout_s=1, transport=httpx.MockTransport(handler), now=NOW)


def respond(status: int = 200, html: str = "", headers: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=html, headers={"content-type": "text/html; charset=utf-8", **(headers or {})})

    return handler


# -- generic -----------------------------------------------------------------------

@pytest.mark.parametrize("status", [404, 410])
def test_not_found_is_gone(status):
    verdict, detail = run("https://example.com/job/1", respond(status, page("")))
    assert verdict == "gone" and str(status) in detail


@pytest.mark.parametrize("status", [401, 403, 429, 500, 502, 503])
def test_blocks_and_server_errors_are_inconclusive(status):
    assert run("https://example.com/job/1", respond(status, page("")))[0] == "inconclusive"


def test_timeout_is_inconclusive():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    verdict, detail = run("https://example.com/job/1", handler)
    assert verdict == "inconclusive" and "within" in detail


def test_connection_error_is_inconclusive():
    def handler(request):
        raise httpx.ConnectError("dns", request=request)

    assert run("https://example.com/job/1", handler)[0] == "inconclusive"


def test_cloudflare_challenge_is_inconclusive():
    html = page('<form id="challenge-form" action="/cdn-cgi/challenge-platform/h/b"></form>', title="Just a moment...")
    assert run("https://example.com/job/1", respond(200, html))[0] == "inconclusive"
    assert run("https://example.com/job/1", respond(200, page("x"), {"cf-mitigated": "challenge"}))[0] == "inconclusive"


def test_plain_200_is_online():
    assert run("https://example.com/job/1", respond(200, page("<h1>Python Dev</h1>")))[0] == "online"


def test_non_html_is_inconclusive():
    handler = lambda request: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    assert run("https://example.com/job/1", handler)[0] == "inconclusive"


def test_missing_url_is_inconclusive():
    assert check_online("", timeout_s=1)[0] == "inconclusive"
    assert check_online("mailto:x@example.com", timeout_s=1)[0] == "inconclusive"


def test_json_ld_valid_through_in_past_is_gone():
    ld = json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "validThrough": "2026-10-01T00:00:00Z"})
    html = page(f'<script type="application/ld+json">{ld}</script>')
    assert run("https://example.com/job/1", respond(200, html))[0] == "gone"
    ld_future = ld.replace("2026-10-01", "2026-12-01")
    html = page(f'<script type="application/ld+json">{ld_future}</script>')
    assert run("https://example.com/job/1", respond(200, html))[0] == "online"


def redirecting(final_path: str, final_html: str, final_status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != final_path:
            return httpx.Response(308, headers={"location": final_path})
        return httpx.Response(final_status, text=final_html, headers={"content-type": "text/html"})

    return handler


def test_generic_redirect_to_home_is_gone_elsewhere_inconclusive():
    assert run("https://example.com/job/1", redirecting("/", page("home")))[0] == "gone"
    assert run("https://example.com/job/1", redirecting("/login", page("login")))[0] == "inconclusive"


# -- justjoin.it -----------------------------------------------------------------------

def justjoin(active: str, expired_at: str = "2026-12-01T10:00:00.1234567Z") -> str:
    data = f'\\"isOfferActive\\":{active},\\"expiredAt\\":\\"{expired_at}\\"'
    return page(f'<script>self.__next_f.push([1,"{{{data}}}"])</script>')


def test_justjoin_active_offer_is_online():
    verdict, detail = run("https://justjoin.it/job-offer/acme-python", respond(200, justjoin("true")))
    assert verdict == "online" and "active" in detail


def test_justjoin_inactive_offer_is_gone():
    assert run("https://justjoin.it/job-offer/acme-python", respond(200, justjoin("false")))[0] == "gone"


def test_justjoin_redirect_away_from_offer_is_gone():
    assert run("https://justjoin.it/job-offer/acme-python", redirecting("/job-offers/all-locations", page("list")))[0] == "gone"


# -- nofluffjobs.com ----------------------------------------------------------------------

def nofluff(status: str | None, expires: str = "2026-12-14T23:59:59", banner: bool = False) -> str:
    state: dict = {"translations_pl-PL": {"EXPIRED": "Te oferty pracy nie są już dostępne"}}
    if status is not None:
        state["/posting/acme-python-remote?salaryCurrency=original&region=pl"] = {
            "status": status,
            "expiresAt": expires,
            "location": {"places": [{"url": "acme-python-remote"}]},
        }
    body = f'<script id="serverApp-state" type="application/json">{json.dumps(state)}</script>'
    if banner:
        body += '<div class="banner"> Pracodawca nie przyjmuje już aplikacji na tę ofertę </div>'
    return page(body)


def test_nofluff_published_is_online():
    assert run("https://nofluffjobs.com/pl/job/acme-python-remote", respond(200, nofluff("PUBLISHED")))[0] == "online"


def test_nofluff_expired_status_is_gone():
    # Long-expired offers render a category list at the same URL with HTTP 200.
    verdict, detail = run("https://nofluffjobs.com/pl/job/acme-python-remote", respond(200, nofluff("EXPIRED")))
    assert verdict == "gone" and "expired" in detail


def test_nofluff_published_but_past_expiry_is_gone():
    html = nofluff("PUBLISHED", expires="2026-11-01T23:59:59")
    assert run("https://nofluffjobs.com/pl/job/acme-python-remote", respond(200, html))[0] == "gone"


def test_nofluff_rendered_banner_without_state_is_gone():
    assert run("https://nofluffjobs.com/pl/job/acme-python-remote", respond(200, nofluff(None, banner=True)))[0] == "gone"


def test_nofluff_unknown_status_is_inconclusive():
    assert run("https://nofluffjobs.com/pl/job/acme-python-remote", respond(200, nofluff("ON_HOLD")))[0] == "inconclusive"


# -- bulldogjob.pl -----------------------------------------------------------------------------

def bulldog(ends_at: str, state: str = "published", ended_span: bool = False) -> str:
    data = {"props": {"pageProps": {"data": {"job": {"endsAt": ends_at, "state": state}}}}}
    body = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    if ended_span:
        body += '<span class="jsx-1 font-bold text-2xl">Oferta zakończona</span>'
    return page(body)


BULLDOG = "https://bulldogjob.pl/companies/jobs/260788-python-dev-warszawa-acme"


def test_bulldog_published_is_online():
    assert run(BULLDOG, respond(200, bulldog("2026-12-05T23:59:59+01:00")))[0] == "online"


def test_bulldog_ended_is_gone():
    verdict, detail = run(BULLDOG, respond(200, bulldog("2026-11-17T08:20:35+01:00", ended_span=True)))
    assert verdict == "gone" and "zakończona" in detail
    assert run(BULLDOG, respond(200, bulldog("2026-11-10T08:20:35+01:00")))[0] == "gone"


def test_bulldog_redirect_to_job_list_is_gone():
    assert run(BULLDOG, redirecting("/companies/jobs", page("Oferty pracy z IT")))[0] == "gone"


# -- olx.pl -----------------------------------------------------------------------------------------

def test_olx_active_and_empty_shell():
    active = page('<script>window.__PRERENDERED_STATE__= "{\\"ad\\":{\\"status\\":\\"active\\"}}";</script>')
    assert run("https://www.olx.pl/oferta/praca/dev-CID4-ID1.html", respond(200, active))[0] == "online"
    shell = "<html><head></head><body><div id=root></div></body></html>"
    assert run("https://www.olx.pl/oferta/praca/dev-CID4-ID1.html", respond(200, shell))[0] == "inconclusive"
