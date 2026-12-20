"""Status caching cannot change clocks, hide failures, or duplicate concurrent DB reads."""

import asyncio

import pytest

from app.status_cache import StatusCache, StatusReadUnavailable


async def test_singleflight_preserves_cutoff_and_copy_isolation():
    cache = StatusCache()
    calls = []

    async def load(at):
        calls.append(at)
        await asyncio.sleep(0)
        return {"as_of": at, "items": [1]}

    results = await asyncio.gather(*(cache.get(load) for _ in range(8)))
    assert len(calls) == 1
    assert {r["as_of"] for r in results} == {calls[0]}
    assert sum(r["read_cache"]["status"] == "COMPUTED" for r in results) == 1
    results[0]["items"].clear()
    assert (await cache.get(load))["items"] == [1]


async def test_expiry_refresh_failure_never_returns_old_value(monkeypatch):
    import app.status_cache as module

    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    cache = StatusCache(60)

    async def load(at):
        return {"as_of": at, "value": 1}

    first = await cache.get(load)
    now[0] += 59
    assert (await cache.get(load))["as_of"] == first["as_of"]
    now[0] += 1

    async def unavailable(at):
        raise TimeoutError("not logged")

    with pytest.raises(StatusReadUnavailable):
        await cache.get(unavailable)
    # Recovery retries rather than treating a failure as a successful refresh.
    now[0] += 5
    recovered = await cache.get(load)
    assert recovered["read_cache"]["status"] == "COMPUTED"


async def test_cancelled_reader_does_not_poison_cache():
    cache = StatusCache()
    started = asyncio.Event()
    release = asyncio.Event()

    async def load(at):
        started.set()
        await release.wait()
        return {"as_of": at}

    task = asyncio.create_task(cache.get(load))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    assert "as_of" in await cache.get(load)


async def test_timeout_does_not_restart_shared_work_or_serve_expired_value():
    cache = StatusCache(wait_seconds=0.001)
    release = asyncio.Event()
    calls = []

    async def load(at):
        calls.append(at)
        await release.wait()
        return {"as_of": at}

    with pytest.raises(StatusReadUnavailable):
        await cache.get(load)
    with pytest.raises(StatusReadUnavailable):
        await cache.get(load)
    assert len(calls) == 1
    release.set()
    result = await cache.get(load)
    assert result["as_of"] == calls[0]


async def test_concurrent_failed_reads_are_coalesced_without_stale_fallback():
    cache = StatusCache()
    calls = []

    async def unavailable(at):
        calls.append(at)
        await asyncio.sleep(0)
        raise ValueError("private driver data")

    results = await asyncio.gather(
        *(cache.get(unavailable) for _ in range(8)), return_exceptions=True
    )
    assert len(calls) == 1
    assert all(isinstance(r, StatusReadUnavailable) and str(r) == "" for r in results)

async def test_refresh_ahead_returns_only_unexpired_cutoff_and_replaces_on_success():
    cache = StatusCache(ttl_seconds=120, refresh_ahead_seconds=60)
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def load(at):
        calls.append(at)
        if len(calls) == 2:
            started.set()
            await release.wait()
        return {"as_of": at, "count": len(calls)}

    first = await cache.get(load)
    cache._started -= 61
    current = await cache.get(load)
    assert current["as_of"] == first["as_of"]
    assert current["read_cache"]["age_seconds"] < current["read_cache"]["ttl_seconds"]
    await started.wait()
    assert len(calls) == 2
    pending = cache._pending
    release.set()
    await pending
    refreshed = await cache.get(load)
    assert refreshed["as_of"] == calls[1]
    assert refreshed["count"] == 2
