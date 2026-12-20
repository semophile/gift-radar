"""Strict ordinary Getgems ReadApi transport; no wallet or write methods."""

import asyncio
import json
import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any
from weakref import WeakKeyDictionary

import httpx
from pydantic import SecretStr

BASE_URL = "https://api.getgems.io/public-api"
BODY_LIMIT = 2_000_000
ADDRESS = re.compile(r"(?:[EU]Q[A-Za-z0-9_-]{46}|(?:0|-1):[0-9a-fA-F]{64})$")
HISTORY_TYPES = frozenset(
    {
        "mint",
        "transfer",
        "sold",
        "cancelSale",
        "putUpForSale",
        "putUpForAuction",
        "cancelAuction",
        "burn",
        "luckyBuy",
        "bundleSale",
    }
)
PAGE = frozenset({"limit", "after"})
HISTORY = PAGE | {"minTime", "maxTime", "types", "reverse"}
STATIC_PARAMETERS: dict[str, frozenset[str]] = {
    "/v1/gifts/collections": PAGE,
    "/v1/gifts/collections/top": PAGE | {"kind"},
    "/v1/collections/top": PAGE | {"kind"},
    "/v1/nfts/history/gifts": HISTORY,
    "/v1/nfts/offchain/on-sale/gifts": PAGE,
    "/v1/server-status": frozenset(),
}
STATIC = frozenset(STATIC_PARAMETERS)
# Exact ordinary ReadApi contracts from the official OpenAPI. Owner/user routes,
# Special GiftApi and reindex/mint/write routes are deliberately absent.
ADDRESS_PARAMETERS: dict[str, frozenset[str]] = {
    "/v1/collection/attributes/": frozenset(),
    "/v1/collection/basic-info/": frozenset(),
    "/v1/collection/history/": HISTORY,
    "/v1/collection/stats-count/": frozenset(),
    "/v1/collection/stats/": frozenset(),
    "/v1/collection/": frozenset(),
    "/v1/nft/history/": HISTORY,
    "/v1/nft/": frozenset({"addRarity"}),
    "/v1/nfts/collection/": PAGE | {"addRarity"},
    "/v1/nfts/on-sale/": PAGE | {"exp"},
    "/v1/nfts/offchain/on-sale/": PAGE,
    "/v1/offers/collection/": PAGE,
    "/v1/offers/nft/": PAGE,
}
SAFE_RATE_HEADERS = {
    "x-ratelimit-limit": "rate_limit_limit",
    "x-ratelimit-remaining": "rate_limit_remaining",
    "x-ratelimit-reset": "rate_limit_reset",
    "ratelimit-limit": "rate_limit_limit",
    "ratelimit-remaining": "rate_limit_remaining",
    "ratelimit-reset": "rate_limit_reset",
}
_monotonic = time.monotonic
_wall_time = time.time
_sleep = asyncio.sleep


def _parameters(path: str) -> frozenset[str] | None:
    if path in STATIC_PARAMETERS:
        return STATIC_PARAMETERS[path]
    for prefix, names in ADDRESS_PARAMETERS.items():
        if path.startswith(prefix) and ADDRESS.fullmatch(path[len(prefix) :]):
            return names
    return None


def allowed(path: str) -> bool:
    return _parameters(path) is not None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 2**63 - 1 else None


def _query(names: frozenset[str], values: Mapping[str, object]) -> list[tuple[str, str]]:
    if set(values) - names:
        raise ValueError("getgems_query_parameter_denied")
    result: list[tuple[str, str]] = []
    for name, value in values.items():
        if name == "limit":
            if type(value) is not int or not 1 <= value <= 100:
                raise ValueError("getgems_limit_invalid")
            result.append((name, str(value)))
        elif name == "after":
            if not isinstance(value, str) or len(value) > 1024:
                raise ValueError("getgems_cursor_invalid")
            result.append((name, value))
        elif name in {"minTime", "maxTime"}:
            # Inclusive Unix timestamps in milliseconds, int64 >= 1.
            if type(value) is not int or not 1 <= value <= 2**63 - 1:
                raise ValueError("getgems_history_time_invalid")
            result.append((name, str(value)))
        elif name in {"reverse", "addRarity", "exp"}:
            if type(value) is not bool:
                raise ValueError("getgems_boolean_invalid")
            result.append((name, "true" if value else "false"))
        elif name == "kind":
            if not isinstance(value, str) or value not in {"day", "week", "month", "all"}:
                raise ValueError("getgems_top_kind_invalid")
            result.append((name, value))
        elif name == "types":
            if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or not value:
                raise ValueError("getgems_history_types_invalid")
            if any(not isinstance(item, str) or item not in HISTORY_TYPES for item in value):
                raise ValueError("getgems_history_types_invalid")
            # OpenAPI array uses default form/explode serialization (repeated keys).
            result.extend((name, str(item)) for item in dict.fromkeys(value))
    if "minTime" in values and "maxTime" in values:
        minimum, maximum = values["minTime"], values["maxTime"]
        if isinstance(minimum, int) and isinstance(maximum, int) and minimum > maximum:
            raise ValueError("getgems_history_time_range_invalid")
    return result


@dataclass
class _RateState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_started: float | None = None
    next_request_at: float = 0
    cooldown_until: float = 0
    request_gap_seconds: float = 1


# All clients share one fixed-host limiter per loop. Weak keys avoid reusing
# a bound asyncio.Lock after loop teardown; no credentials are retained.
_RATE_STATES: WeakKeyDictionary[asyncio.AbstractEventLoop, _RateState] = WeakKeyDictionary()


class ReadApi:
    """Explicit read-only client with shared pacing and restorable cooldown metadata."""

    def __init__(
        self,
        key: SecretStr | None,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        request_gap_seconds: float = 1,
        rate_state: Mapping[str, object] | None = None,
    ) -> None:
        gap = _number(request_gap_seconds)
        if gap is None or gap < 1:
            raise ValueError("getgems_request_gap_invalid")
        self.key = key
        self._request_gap_seconds = gap
        self._restored = dict(rate_state or {})
        self.client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=20,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    def _state(self) -> _RateState:
        loop = asyncio.get_running_loop()
        state = _RATE_STATES.setdefault(loop, _RateState())
        state.request_gap_seconds = max(state.request_gap_seconds, self._request_gap_seconds)
        restored_gap = _number(self._restored.get("request_gap_seconds"))
        if restored_gap is not None and restored_gap >= 1:
            state.request_gap_seconds = max(state.request_gap_seconds, restored_gap)
        for name, attribute in (
            ("cooldown_until_epoch_seconds", "cooldown_until"),
            ("next_request_epoch_seconds", "next_request_at"),
        ):
            restored = _number(self._restored.get(name))
            if restored is not None:
                setattr(state, attribute, max(getattr(state, attribute), restored))
        self._restored.clear()
        return state

    def rate_state(self) -> dict[str, float]:
        """Persist numeric values to retain server cooldown after restart."""
        state = self._state()
        return {
            "cooldown_until_epoch_seconds": state.cooldown_until,
            "next_request_epoch_seconds": state.next_request_at,
            "request_gap_seconds": state.request_gap_seconds,
        }

    async def close(self) -> None:
        await self.client.aclose()

    async def read(
        self,
        path: str,
        *,
        limit: int = 1,
        after: str | None = None,
        types: Sequence[str] | None = None,
        min_time: int | None = None,
        max_time: int | None = None,
        add_rarity: bool | None = None,
        reverse: bool | None = None,
        kind: str | None = None,
        exp: bool | None = None,
        query: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        names = _parameters(path)
        if names is None:
            raise ValueError("getgems_read_endpoint_denied")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("getgems_limit_invalid")
        values: dict[str, object] = {}
        if "limit" in names:
            values["limit"] = limit
        elif limit != 1:
            raise ValueError("getgems_query_parameter_denied")
        for name, value in (
            ("after", after),
            ("types", types),
            ("minTime", min_time),
            ("maxTime", max_time),
            ("addRarity", add_rarity),
            ("reverse", reverse),
            ("kind", kind),
            ("exp", exp),
        ):
            if value is not None:
                values[name] = value
        for name, query_value in (query or {}).items():
            if name in values and name != "limit":
                raise ValueError("getgems_duplicate_query_parameter")
            if name == "limit" and limit != 1:
                raise ValueError("getgems_duplicate_query_parameter")
            values[name] = query_value
        params = tuple(_query(names, values))
        if not self.key or not self.key.get_secret_value().strip():
            return {"status": "AUTH_KEY_REQUIRED", "payload": None}
        headers = {"Authorization": self.key.get_secret_value(), "Accept": "application/json"}
        state = self._state()
        async with state.lock:
            # Serialize through response processing so callers observe any 429 first.
            await self._wait(state)
            started = _monotonic()
            state.last_started = started
            state.next_request_at = _wall_time() + state.request_gap_seconds
            try:
                # Fixed absolute URL prevents an accidental base_url change leaking auth.
                async with self.client.stream(
                    "GET",
                    BASE_URL + path,
                    headers=headers,
                    params=params,
                ) as response:
                    metadata: dict[str, Any] = {
                        "endpoint": path,
                        "http_status": response.status_code,
                        "latency_seconds": round(_monotonic() - started, 3),
                    }
                    for header, safe_name in SAFE_RATE_HEADERS.items():
                        numeric = _number(response.headers.get(header))
                        if numeric is not None:
                            metadata[safe_name] = numeric
                    if response.status_code == 429:
                        delay = self._retry_after(response.headers.get("retry-after"))
                        state.cooldown_until = max(state.cooldown_until, _wall_time() + delay)
                        metadata["retry_after_seconds"] = delay
                    metadata.update(self.rate_state())
                    if response.status_code != 200:
                        # Error bodies, request objects and arbitrary headers never escape.
                        status = {
                            401: "AUTH_REJECTED",
                            403: "ACCESS_DENIED",
                            429: "RATE_LIMITED",
                        }.get(response.status_code, "HTTP_ERROR")
                        return {**metadata, "status": status, "payload": None}
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > BODY_LIMIT:
                            return {**metadata, "status": "RESPONSE_TOO_LARGE", "payload": None}
                        body.extend(chunk)
                    try:
                        payload = json.loads(body)
                    except (ValueError, UnicodeError):
                        return {**metadata, "status": "INVALID_RESPONSE", "payload": None}
                    return {**metadata, "status": "OK", "payload": payload}
            except asyncio.CancelledError:
                raise
            except Exception:
                return {
                    "endpoint": path,
                    "status": "READ_UNAVAILABLE",
                    "payload": None,
                    **self.rate_state(),
                }

    @staticmethod
    async def _wait(state: _RateState) -> None:
        while True:
            monotonic_delay = (
                0
                if state.last_started is None
                else state.last_started + state.request_gap_seconds - _monotonic()
            )
            delay = max(
                monotonic_delay,
                state.next_request_at - _wall_time(),
                state.cooldown_until - _wall_time(),
            )
            if delay <= 0:
                return
            await _sleep(delay)

    @staticmethod
    def _retry_after(value: str | None) -> float:
        numeric = _number(value)
        if numeric is not None:
            return numeric
        if value:
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return max(0, parsed.timestamp() - _wall_time())
            except (ValueError, TypeError, OverflowError):
                pass
        # Back off on every 429 even when Retry-After is missing or malformed.
        return 60
