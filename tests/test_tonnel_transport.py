"""Exercise the real read-only wrapper with a synthetic curl session, without network."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from curl_cffi.requests.exceptions import RequestException

from app.adapters.http import MarketHTTPError, ReadOnlyHTTP
from app.adapters.tonnel_transport import TonnelTransport
from app.config import Settings

URL = "https://gifts2.tonnel.network/api/pageGifts"


@pytest.fixture
def curl(monkeypatch):
    state = SimpleNamespace(
        sessions=[], calls=[], status=200, headers={}, chunks=[b'[{"price":1.123456789}]'],
        error=None, delay=0,
    )

    class Session:
        def __init__(self, **options):
            self.options, self.closed = options, False
            state.sessions.append(self)

        async def request(self, method, url, **options):
            state.calls.append((method, url, options))
            if state.delay:
                await asyncio.sleep(state.delay)
            if state.error is not None:
                raise state.error
            for chunk in state.chunks:
                if options["content_callback"](chunk) != len(chunk):
                    raise RequestException("synthetic_sensitive_body", code=23)
            return SimpleNamespace(status_code=state.status, headers=httpx.Headers(state.headers))

        async def close(self):
            self.closed = True

    monkeypatch.setattr("app.adapters.tonnel_transport.AsyncSession", Session)
    return state


def api(**options):
    settings = Settings(_env_file=None, request_interval_seconds=0, max_retries=0, **options)
    return ReadOnlyHTTP(
        "https://gifts2.tonnel.network", frozenset({("POST", "/api/pageGifts")}),
        settings, headers={"Origin": "https://marketplace.tonnel.network"},
        transport=TonnelTransport(settings),
    )


async def test_decimal_no_double_decompression_no_cookies_and_safe_session(curl):
    curl.headers = {"Content-Encoding": "gzip", "Content-Length": "999",
                    "Set-Cookie": "synthetic_cookie=value", "Date": "Sun, 11 Oct 2026 15:00:00 GMT"}
    client = api()
    for _ in range(2):
        result = await client.request("POST", "/api/pageGifts", json={"user_auth": "synthetic"})
        assert result == [{"price": Decimal("1.123456789")}]
    assert len(curl.sessions) == 1
    assert curl.sessions[0].options == {
        "impersonate": "chrome", "trust_env": False, "verify": True,
        "allow_redirects": False, "max_redirects": 0, "discard_cookies": True,
        "retry": 0, "max_clients": 1, "timeout": 30,
    }
    for method, url, options in curl.calls:
        assert method == "POST" and url == URL
        assert options["allow_redirects"] is False and options["discard_cookies"] is True
        headers = httpx.Headers(options["headers"])
        assert "cookie" not in headers and "user-agent" not in headers
        assert headers["origin"] == "https://marketplace.tonnel.network"
    assert "set-cookie" not in client.last_response["headers"]
    await client.close()
    assert curl.sessions[0].closed


@pytest.mark.parametrize("method,url", [
    ("GET", URL), ("POST", "http://gifts2.tonnel.network/api/pageGifts"),
    ("POST", "https://evil.example/api/pageGifts"),
    ("POST", "https://gifts2.tonnel.network/api/buyGift"),
    ("POST", URL + "?action=buy"), ("POST", URL + "#fragment"),
    ("POST", "https://user@gifts2.tonnel.network/api/pageGifts"),
    ("POST", "https://gifts2.tonnel.network:444/api/pageGifts"),
])
async def test_transport_rejects_forbidden_destination_before_sending(curl, method, url):
    transport = TonnelTransport(Settings(_env_file=None))
    with pytest.raises(MarketHTTPError, match="endpoint_not_allowed"):
        await transport.handle_async_request(httpx.Request(method, url))
    assert not curl.calls and not curl.sessions
    await transport.aclose()


async def test_transport_rejects_explicit_cookie(curl):
    transport = TonnelTransport(Settings(_env_file=None))
    with pytest.raises(MarketHTTPError, match="cookie_not_allowed"):
        await transport.handle_async_request(httpx.Request("POST", URL, headers={"Cookie": "x=y"}))
    assert not curl.calls
    await transport.aclose()


@pytest.mark.parametrize("status,code", [(302, "unexpected_status"), (401, "access_denied"),
                                       (403, "access_denied")])
async def test_no_redirects_or_hidden_retries_on_denial(curl, status, code):
    curl.status, curl.headers = status, {"Location": "https://evil.example/"}
    client = api()
    with pytest.raises(MarketHTTPError, match=code):
        await client.request("POST", "/api/pageGifts", json={})
    assert len(curl.calls) == 1
    await client.close()


async def test_retry_after_cooldown_is_owned_by_shared_guard(curl):
    curl.status, curl.headers = 429, {"Retry-After": "600"}
    client = api()
    for _ in range(2):
        with pytest.raises(MarketHTTPError, match="rate_limited"):
            await client.request("POST", "/api/pageGifts", json={})
    assert len(curl.calls) == 1
    await client.close()


async def test_callback_aborts_decoded_body_before_over_limit(curl):
    curl.chunks = [b"x" * 512, b"x" * 513]
    client = api(http_max_response_bytes=1024)
    with pytest.raises(MarketHTTPError, match="response_too_large") as caught:
        await client.request("POST", "/api/pageGifts", json={})
    assert "synthetic_sensitive_body" not in str(caught.value)
    assert len(curl.calls) == 1
    await client.close()


@pytest.mark.parametrize("number,code", [(28, "request_timeout"), (7, "transport_error")])
async def test_native_errors_do_not_expose_error_message(curl, number, code):
    curl.error = RequestException("synthetic_sensitive_body", code=number)
    client = api()
    with pytest.raises(MarketHTTPError) as caught:
        await client.request("POST", "/api/pageGifts", json={})
    assert str(caught.value) == code
    await client.close()


async def test_total_timeout_cancels_waiting_curl_request(curl):
    curl.delay = 0.1
    client = api(request_timeout_seconds=0.01)
    with pytest.raises(MarketHTTPError, match="request_timeout"):
        await client.request("POST", "/api/pageGifts", json={})
    await client.close()
    assert curl.sessions[0].closed
