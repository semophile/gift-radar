"""Synthetic checks for the metadata that may be retained with live fixtures."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from app.adapters.http import MarketHTTPError, ReadOnlyHTTP, safe_response_headers
from app.config import Settings

RATE_HEADERS = (
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-rate-limit-limit",
    "x-rate-limit-remaining",
    "x-rate-limit-reset",
    "ratelimit-limit",
    "ratelimit-remaining",
    "ratelimit-reset",
)


def client(handler):
    return ReadOnlyHTTP(
        "https://market.example",
        frozenset({("GET", "/items"), ("POST", "/query")}),
        Settings(_env_file=None, request_interval_seconds=0, max_retries=0),
        headers={"Authorization": "synthetic-auth-secret"},
        transport=httpx.MockTransport(handler),
    )


def test_header_allowlist_drops_sensitive_and_unrelated_headers():
    headers = httpx.Headers(
        {
            "Date": "Sun, 11 Oct 2026 08:01:02 GMT",
            "X-RateLimit-Remaining": "49",
            "Authorization": "synthetic-auth-secret",
            "Set-Cookie": "session=synthetic-cookie-secret",
            "Cookie": "session=synthetic-cookie-secret",
            "WWW-Authenticate": 'Bearer error="synthetic-auth-secret"',
            "Location": "https://market.example/?token=synthetic-query-secret",
            "X-Request-ID": "synthetic-user-id",
            "X-Private-Data": "synthetic-personal-data",
            "Server": "synthetic-unneeded-server",
        }
    )
    result = safe_response_headers(headers)
    assert result == {
        "date": "2026-10-11T08:01:02+00:00",
        "x-ratelimit-remaining": "49",
    }
    assert "synthetic" not in json.dumps(result)


@pytest.mark.parametrize("header", RATE_HEADERS)
@pytest.mark.parametrize("value", ["0", "50", "1791705662", "1.125"])
def test_numeric_rate_headers_preserve_exact_valid_value(header, value):
    assert safe_response_headers(httpx.Headers({header.upper(): value})) == {header: value}


@pytest.mark.parametrize("header", ["retry-after", "x-ratelimit-limit", "ratelimit-reset"])
@pytest.mark.parametrize(
    "value",
    [
        "synthetic-auth-secret",
        "-1",
        "+1",
        "1e6",
        "NaN",
        "inf",
        "50;w=60",
        "1,2",
        "١٢٣",
        "1234567890123",
        "1.1234567",
        "1\r\nSet-Cookie: synthetic-cookie-secret",
    ],
)
def test_non_numeric_rate_headers_are_omitted(header, value):
    assert safe_response_headers(httpx.Headers({header: value}, encoding="utf-8")) == {}


@pytest.mark.parametrize("header", ["date", "retry-after"])
@pytest.mark.parametrize(
    "value",
    [
        "Sun, 11 Oct 2026 10:01:02 +0200",
        "Sun, 11 Oct 2026 08:01:02 GMT",
    ],
)
def test_aware_http_dates_are_normalized_to_utc(header, value):
    assert safe_response_headers(httpx.Headers({header: value})) == {
        header: "2026-10-11T08:01:02+00:00"
    }


@pytest.mark.parametrize("header", ["date", "retry-after"])
@pytest.mark.parametrize(
    "value",
    [
        "synthetic-auth-secret",
        "Sun, 11 Oct 2026 08:01:02",
        "Sun, 32 Oct 2026 08:01:02 GMT",
        "x" * 129,
    ],
)
def test_invalid_naive_and_oversize_http_dates_are_omitted(header, value):
    assert safe_response_headers(httpx.Headers({header: value})) == {}


def test_duplicate_numeric_headers_are_not_misreported_as_one_limit():
    headers = httpx.Headers([("x-ratelimit-limit", "50"), ("x-ratelimit-limit", "100")])
    assert safe_response_headers(headers) == {}


async def test_success_metadata_contains_no_query_body_or_authentication():
    def handler(request):
        assert request.headers["authorization"] == "synthetic-auth-secret"
        return httpx.Response(
            200,
            json={"items": [{"private": "synthetic-response-secret"}]},
            headers={
                "Date": "Sun, 11 Oct 2026 08:01:02 GMT",
                "X-RateLimit-Remaining": "49",
                "Set-Cookie": "session=synthetic-cookie-secret",
            },
        )

    api = client(handler)
    try:
        assert api.last_response is None
        before = datetime.now(UTC)
        result = await api.request("POST", "/query", json={"user_auth": "synthetic-body-secret"})
        after = datetime.now(UTC)
        assert result["items"][0]["private"] == "synthetic-response-secret"
        metadata = api.last_response
        assert metadata is not None
        assert set(metadata) == {"path", "status", "received_at", "headers", "elapsed_ms"}
        assert metadata["path"] == "/query"
        assert metadata["status"] == 200
        assert before <= datetime.fromisoformat(metadata["received_at"]) <= after
        assert metadata["headers"] == {
            "date": "2026-10-11T08:01:02+00:00",
            "x-ratelimit-remaining": "49",
        }
        assert isinstance(metadata["elapsed_ms"], (int, float))
        assert metadata["elapsed_ms"] >= 0
        assert "synthetic" not in json.dumps(metadata)
        await api.request("GET", "/items", params={"query": "synthetic-query-secret"})
        assert api.last_response["path"] == "/items"
        assert "synthetic" not in json.dumps(api.last_response)
    finally:
        await api.close()


@pytest.mark.parametrize(
    "status,error_code",
    [(401, "access_denied"), (429, "rate_limited"), (503, "upstream_unavailable")],
)
async def test_error_response_metadata_is_safe_without_error_body(status, error_code):
    def handler(request):
        return httpx.Response(
            status,
            text="synthetic-error-body-secret",
            headers={
                "Retry-After": "1",
                "X-RateLimit-Remaining": "0",
                "Set-Cookie": "synthetic-cookie-secret",
            },
        )

    api = client(handler)
    try:
        with pytest.raises(MarketHTTPError, match=error_code):
            await api.request("GET", "/items")
        metadata = api.last_response
        assert metadata is not None
        assert metadata["path"] == "/items"
        assert metadata["status"] == status
        assert metadata["headers"] == {"retry-after": "1", "x-ratelimit-remaining": "0"}
        assert datetime.fromisoformat(metadata["received_at"]).tzinfo is not None
        assert "synthetic" not in json.dumps(metadata)
    finally:
        await api.close()


async def test_metadata_replaces_headers_instead_of_reusing_stale_rate_limits():
    responses = iter(
        [
            httpx.Response(200, json={}, headers={"X-RateLimit-Remaining": "49"}),
            httpx.Response(200, json={}),
        ]
    )
    api = client(lambda request: next(responses))
    try:
        await api.request("GET", "/items")
        assert api.last_response["headers"] == {"x-ratelimit-remaining": "49"}
        await api.request("GET", "/items")
        assert api.last_response["headers"] == {}
    finally:
        await api.close()


async def test_no_response_does_not_fabricate_metadata():
    def handler(request):
        raise httpx.ConnectError("synthetic-transport-secret")

    api = client(handler)
    try:
        with pytest.raises(MarketHTTPError, match="transport_error"):
            await api.request("GET", "/items")
        assert api.last_response is None
    finally:
        await api.close()
