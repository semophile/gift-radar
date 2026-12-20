"""Short-lived, process-local GET read models; never cache historical calculations."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime

from app.domain import utcnow


class StatusReadUnavailable(RuntimeError):
    """Safe read failure; deliberately carries no driver exception or private text."""


class StatusCache:
    """Coalesce concurrent reads. Expired values and failed refreshes are never served."""

    def __init__(
        self,
        ttl_seconds: float = 60,
        wait_seconds: float = 6,
        load_timeout_seconds: float = 15,
        refresh_ahead_seconds: float = 0,
    ):
        self.ttl_seconds = ttl_seconds
        self.wait_seconds = wait_seconds
        self.load_timeout_seconds = load_timeout_seconds
        self.refresh_ahead_seconds = refresh_ahead_seconds
        self._lock = asyncio.Lock()
        self._value: dict | None = None
        self._started = float("-inf")
        self._failed_until = float("-inf")
        self._pending: asyncio.Task | None = None

    def _result(self, computed: bool) -> dict:
        assert self._value is not None
        result = deepcopy(self._value)
        result["read_cache"] = {
            "status": "COMPUTED" if computed else "HIT",
            "age_seconds": round(time.monotonic() - self._started, 3),
            "ttl_seconds": self.ttl_seconds,
            "basis": "display_status_only_original_as_of_preserved",
        }
        return result

    async def _refresh(self, load: Callable[[datetime], Awaitable[dict]]) -> None:
        started = time.monotonic()
        try:
            # A monitor timeout must not cancel shared work just before it
            # completes. The single read task still has its own hard deadline.
            async with asyncio.timeout(self.load_timeout_seconds):
                value = await load(utcnow())
            self._value, self._started = deepcopy(value), started
        except Exception:
            self._failed_until = time.monotonic() + 5
        finally:
            self._pending = None

    async def get(self, load: Callable[[datetime], Awaitable[dict]]) -> dict:
        computed = False
        async with self._lock:
            if self._value is not None and time.monotonic() - self._started < self.ttl_seconds:
                # Refresh BEFORE expiry. The returned value is still within its
                # original freshness budget; expired data remains unavailable.
                if (
                    self.refresh_ahead_seconds > 0
                    and time.monotonic() - self._started
                    >= self.ttl_seconds - self.refresh_ahead_seconds
                    and time.monotonic() >= self._failed_until
                    and self._pending is None
                ):
                    self._pending = asyncio.create_task(self._refresh(load))
                return self._result(False)
            if time.monotonic() < self._failed_until:
                raise StatusReadUnavailable from None
            if self._pending is None:
                self._pending = asyncio.create_task(self._refresh(load))
                computed = True
            pending = self._pending
        try:
            await asyncio.wait_for(asyncio.shield(pending), timeout=self.wait_seconds)
        except TimeoutError:
            raise StatusReadUnavailable from None
        if self._value is None or time.monotonic() - self._started >= self.ttl_seconds:
            raise StatusReadUnavailable from None
        return self._result(computed)
