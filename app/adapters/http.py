"""Allowlisted read-only HTTP transport; never expose upstream error material."""

import asyncio
import json as json_module
import math
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.adapters.base import SourceUnavailable
from app.config import Settings


class MarketHTTPError(SourceUnavailable):
    def __init__(self, code: str, status_code: int | None = None) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _reject_constant(value: str) -> None:
    raise ValueError("non_finite_number")


def safe_response_headers(headers: httpx.Headers) -> dict[str, str]:
    """Retain validated timing/rate metadata only; never authentication headers."""
    result = {}
    for key in (
        "date",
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
    ):
        value = headers.get(key)
        if value is None or len(value) > 128:
            continue
        if key != "date" and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
            result[key] = value
        elif key in ("date", "retry-after"):
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is not None:
                    result[key] = date.astimezone(UTC).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
    return result


class ReadOnlyHTTP:
    def __init__(
        self,
        base_url: str,
        allowed: frozenset[tuple[str, str]],
        settings: Settings,
        headers: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        url = urlsplit(base_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise ValueError("invalid_market_origin")
        self._allowed = allowed
        self._settings = settings
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._cooldown_until = 0.0
        self.last_response: dict[str, Any] | None = None
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            transport=transport,
            timeout=settings.request_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        )

    @property
    def cooldown_remaining_seconds(self) -> float:
        return max(0.0, self._cooldown_until - time.monotonic())

    @staticmethod
    def _retry_after(value: str | None) -> float:
        if value is None:
            return 1.0
        try:
            seconds = float(value)
            return max(0.0, seconds) if math.isfinite(seconds) else 1.0
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                return max(0.0, (date - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return 1.0

    async def request(
        self,
        method: str,
        path: str,
        params: Any = None,
        json: Any = None,
    ) -> Any:
        # POST is permitted only for an adapter's audited read-only query endpoint.
        if (
            (method, path) not in self._allowed
            or method not in ("GET", "POST")
            or not path.startswith("/")
            or path.startswith("//")
            or any(token in path for token in ("?", "#", "\\", "%", ".."))
        ):
            raise MarketHTTPError("endpoint_not_allowed")
        async with self._lock:
            self.last_response = None
            if self._cooldown_until > time.monotonic():
                raise MarketHTTPError("rate_limited", 429)
            for attempt in range(self._settings.max_retries + 1):
                delay = max(self._next_request, self._cooldown_until) - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self._next_request = time.monotonic() + self._settings.request_interval_seconds
                error = None
                started = time.monotonic()
                try:
                    async with asyncio.timeout(self._settings.request_timeout_seconds):
                        async with self._client.stream(
                            method,
                            path,
                            params=params,
                            json=json,
                        ) as response:
                            status = response.status_code
                            self.last_response = {
                                "path": path,
                                "status": status,
                                "elapsed_ms": round((time.monotonic() - started) * 1000),
                                "received_at": datetime.now(UTC).isoformat(),
                                "headers": safe_response_headers(response.headers),
                            }
                            if status == 429:
                                delay = self._retry_after(response.headers.get("retry-after"))
                                self._cooldown_until = time.monotonic() + delay
                                error = MarketHTTPError("rate_limited", status)
                            elif status >= 500:
                                error = MarketHTTPError("upstream_unavailable", status)
                            elif status in (401, 403):
                                raise MarketHTTPError("access_denied", status)
                            elif not 200 <= status < 300:
                                raise MarketHTTPError("unexpected_status", status)
                            else:
                                body = bytearray()
                                async for chunk in response.aiter_bytes():
                                    if (
                                        len(body) + len(chunk)
                                        > self._settings.http_max_response_bytes
                                    ):
                                        raise MarketHTTPError("response_too_large")
                                    body.extend(chunk)
                                try:
                                    result = json_module.loads(
                                        body,
                                        parse_float=Decimal,
                                        parse_constant=_reject_constant,
                                    )
                                except (ValueError, UnicodeError, RecursionError):
                                    raise MarketHTTPError("invalid_json") from None
                                if not isinstance(result, (dict, list)):
                                    raise MarketHTTPError("invalid_response")
                                self.last_response["elapsed_ms"] = round(
                                    (time.monotonic() - started) * 1000
                                )
                                return result
                except (TimeoutError, httpx.TimeoutException):
                    error = MarketHTTPError("request_timeout")
                except httpx.DecodingError:
                    raise MarketHTTPError("invalid_response_encoding") from None
                except httpx.TransportError:
                    error = MarketHTTPError("transport_error")
                assert error is not None
                if (
                    attempt == self._settings.max_retries
                    or self._cooldown_until - time.monotonic()
                    > self._settings.request_timeout_seconds
                ):
                    raise error from None
                if error.code != "rate_limited":
                    await asyncio.sleep(min(0.25 * 2**attempt, 5.0))
        raise AssertionError("unreachable")

    async def close(self) -> None:
        await self._client.aclose()
