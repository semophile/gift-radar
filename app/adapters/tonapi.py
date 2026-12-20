"""Pinned REST-v2 contract. GET allowlist; bounded bodies; secrets never in results."""

import asyncio
import base64
import hashlib
import json
import random
import re
import time
from collections import Counter
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from app.config import Settings

CONTRACT = "tonapi-rest-v2-2026-10-15"
HASH = re.compile(r"^[0-9a-fA-F]{64}$")


def address(value: object) -> str | None:
    """Normalize raw/user-friendly addresses, verifying CRC16 and network separately."""
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"(?:0|-1):[0-9a-fA-F]{64}", value):
        return value.lower()
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{48}", value):
            return None
        decoded = base64.urlsafe_b64decode(value)
        crc = 0
        for byte in decoded[:34]:
            crc ^= byte << 8
            for _ in range(8):
                crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
        if decoded[0] & 0x7F not in (0x11, 0x51) or decoded[34:] != crc.to_bytes(2, "big"):
            return None
        workchain = int.from_bytes(decoded[1:2], "big", signed=True)
        return f"{workchain}:{decoded[2:34].hex()}" if workchain in (0, -1) else None
    except (ValueError, TypeError):
        return None


def digest(body: object) -> str:
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def allowed(path: str) -> bool:
    for prefix in ("/v2/nfts/", "/v2/traces/", "/v2/events/"):
        if path.startswith(prefix):
            suffix = path[len(prefix) :]
            return bool(address(suffix) if prefix == "/v2/nfts/" else HASH.fullmatch(suffix))
    return False


def retry_after(value: str | None) -> float:
    try:
        seconds = float(value or "0")
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value or "") - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            seconds = 0
    return max(0.0, min(3600.0, seconds))


class TonapiClient:
    def __init__(self, cfg: Settings, transport=None):
        self.cfg = cfg
        self.metrics: Counter[str] = Counter()
        self.semaphore = asyncio.Semaphore(cfg.tonapi_max_concurrency)
        self.pacing = asyncio.Lock()
        self.reservations = asyncio.Lock()
        self.next_at = 0.0
        self.cooldown_until = 0.0
        from collections.abc import Awaitable, Callable

        self.reserve: Callable[[], Awaitable[bool]] | None = None
        self.http = httpx.AsyncClient(
            base_url=cfg.tonapi_base_url,
            timeout=cfg.tonapi_request_timeout,
            follow_redirects=False,
            transport=transport,
        )

    async def close(self):
        await self.http.aclose()

    async def read(self, path: str) -> dict:
        if not allowed(path):
            raise ValueError("tonapi_read_endpoint_denied")
        key = self.cfg.tonapi_api_key
        if not key or not key.get_secret_value():
            return {"status": "TONAPI_NOT_CONFIGURED"}
        async with self.semaphore:
            for attempt in range(3):
                if time.time() < self.cooldown_until:
                    return {"status": "TONAPI_COOLDOWN"}
                async with self.pacing:
                    await asyncio.sleep(max(0, self.next_at - time.monotonic()))
                    self.next_at = time.monotonic() + 1 / self.cfg.tonapi_rps_limit
                async with self.reservations:
                    if self.reserve is not None and not await self.reserve():
                        return {"status": "TONAPI_BUDGET_EXHAUSTED"}
                self.metrics["requests_total"] += 1
                started = time.monotonic()
                code = "TONAPI_UNAVAILABLE"
                try:
                    async with self.http.stream(
                        "GET", path, headers={"Authorization": "Bearer " + key.get_secret_value()}
                    ) as response:
                        status = response.status_code
                        if status == 200:
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > 2_000_000:
                                    return {"status": "TONAPI_BODY_LIMIT"}
                            try:
                                payload = json.loads(body)
                                if not isinstance(payload, dict):
                                    raise ValueError()
                                fingerprint = digest(payload)
                            except (ValueError, RecursionError):
                                return {"status": "TONAPI_MALFORMED_RESPONSE"}
                            self.metrics["successful_requests"] += 1
                            self.metrics["last_success_epoch"] = int(time.time())
                            return {"status": "OK", "payload": payload, "digest": fingerprint}
                        if status == 429:
                            self.metrics["429_total"] += 1
                            self.cooldown_until = time.time() + max(
                                1, retry_after(response.headers.get("Retry-After"))
                            )
                            return {"status": "TONAPI_RATE_LIMITED"}
                        if status in (401, 403, 404):
                            return {
                                "status": {
                                    401: "TONAPI_AUTH_REJECTED",
                                    403: "TONAPI_ACCESS_DENIED",
                                    404: "TONAPI_NOT_FOUND",
                                }[status]
                            }
                        if status >= 500:
                            self.metrics["5xx_total"] += 1
                            code = "TONAPI_SERVER_ERROR"
                        else:
                            return {"status": "TONAPI_HTTP_REJECTED"}
                except httpx.TimeoutException:
                    self.metrics["timeouts_total"] += 1
                    code = "TONAPI_TIMEOUT"
                except httpx.HTTPError:
                    self.metrics["connection_failures"] += 1
                    code = "TONAPI_CONNECTION_FAILURE"
                finally:
                    self.metrics["latency_milliseconds_total"] += int(
                        1000 * (time.monotonic() - started)
                    )
                if attempt < 2:
                    self.metrics["retry_total"] += 1
                    await asyncio.sleep(0.25 * 2**attempt + random.uniform(0, 0.1))
            return {"status": code}
