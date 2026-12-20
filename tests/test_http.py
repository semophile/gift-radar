import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime

import httpx
import pytest

from app.adapters.http import MarketHTTPError, ReadOnlyHTTP
from app.config import Settings


def client(handler, **settings):
    return ReadOnlyHTTP(
        "https://market.example",
        frozenset({("GET", "/items"), ("POST", "/query")}),
        Settings(request_interval_seconds=0, **settings),
        headers={"Authorization": "secret-token"},
        transport=httpx.MockTransport(handler),
    )


async def test_decimal_and_readonly_post():
    def handler(request):
        assert request.method == "POST"
        assert request.headers["authorization"] == "secret-token"
        return httpx.Response(200, content=b'{"price":0.123456789123456789}')

    api = client(handler)
    try:
        assert await api.request("POST", "/query", json={"page": 1}) == {
            "price": Decimal("0.123456789123456789"),
        }
    finally:
        await api.close()


@pytest.mark.parametrize(
    "method,path",
    [
        ("DELETE", "/items"),
        ("GET", "/other"),
        ("GET", "https://evil.example/items"),
        ("GET", "//evil.example/items"),
        ("GET", "/items?token=secret"),
    ],
)
async def test_allowlist(method, path):
    def handler(request):
        pytest.fail("Forbidden request reached network")

    api = client(handler)
    with pytest.raises(MarketHTTPError, match="endpoint_not_allowed"):
        await api.request(method, path)
    await api.close()


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "access_denied"),
        (403, "access_denied"),
        (302, "unexpected_status"),
    ],
)
async def test_nonretryable_errors_are_safe(status, code):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="secret-token", headers={"Location": "https://evil"})

    api = client(handler)
    with pytest.raises(MarketHTTPError) as caught:
        await api.request("GET", "/items")
    assert str(caught.value) == code
    assert caught.value.status_code == status
    assert calls == 1
    await api.close()


async def test_retry_after_persists_across_calls():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "600"})

    api = client(handler, request_timeout_seconds=0.1)
    for _ in range(2):
        with pytest.raises(MarketHTTPError, match="rate_limited"):
            await api.request("GET", "/items")
    assert calls == 1
    await api.close()


async def test_short_retry_after_retries():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return (
            httpx.Response(429, headers={"Retry-After": "0"})
            if calls == 1
            else (httpx.Response(200, json={"items": []}))
        )

    api = client(handler, max_retries=1)
    assert await api.request("GET", "/items") == {"items": []}
    assert calls == 2
    await api.close()


def test_retry_after_date_and_invalid():
    later = datetime.now(UTC) + timedelta(seconds=60)
    assert 58 < ReadOnlyHTTP._retry_after(format_datetime(later)) <= 60
    assert ReadOnlyHTTP._retry_after("bad") == 1
    assert ReadOnlyHTTP._retry_after("NaN") == 1


@pytest.mark.parametrize(
    "kind,code",
    [
        ("timeout", "request_timeout"),
        ("transport", "transport_error"),
        ("server", "upstream_unavailable"),
    ],
)
async def test_retries_bounded(kind, code):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if kind == "timeout":
            raise httpx.ReadTimeout("secret-token")
        if kind == "transport":
            raise httpx.ConnectError("secret-token")
        return httpx.Response(503, text="secret-token")

    api = client(handler, max_retries=1)
    with pytest.raises(MarketHTTPError) as caught:
        await api.request("GET", "/items")
    assert str(caught.value) == code
    assert calls == 2
    await api.close()


@pytest.mark.parametrize(
    "body,code",
    [
        (b"<html>secret-token</html>", "invalid_json"),
        (b'{"a":', "invalid_json"),
        (b'{"a":NaN}', "invalid_json"),
        (b"null", "invalid_response"),
        (b'"secret-token"', "invalid_response"),
        (b'{"value":"' + b"x" * 2000 + b'"}', "response_too_large"),
    ],
)
async def test_invalid_or_oversize_body(body, code):
    api = client(lambda request: httpx.Response(200, content=body), http_max_response_bytes=1024)
    with pytest.raises(MarketHTTPError, match=code):
        await api.request("GET", "/items")
    await api.close()


class SlowBody(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"{"
        await asyncio.sleep(0.1)
        yield b"}"


async def test_total_timeout_includes_stream_body():
    api = client(
        lambda request: httpx.Response(200, stream=SlowBody()),
        request_timeout_seconds=0.01,
        max_retries=0,
    )
    with pytest.raises(MarketHTTPError, match="request_timeout"):
        await api.request("GET", "/items")
    await api.close()


@pytest.mark.parametrize(
    "origin",
    [
        "http://market.example",
        "https://secret@market.example",
        "https://market.example/path",
    ],
)
def test_origin_validation(origin):
    with pytest.raises(ValueError, match="invalid_market_origin"):
        ReadOnlyHTTP(origin, frozenset(), Settings())


class ChunkedBody(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(3):
            yield b"x" * 512


async def test_stream_limit_without_content_length():
    api = client(
        lambda request: httpx.Response(200, stream=ChunkedBody()),
        http_max_response_bytes=1024,
    )
    with pytest.raises(MarketHTTPError, match="response_too_large"):
        await api.request("GET", "/items")
    await api.close()
