"""Disabled sources are never constructed or scheduled; native paths remain live."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import Settings


class Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get(self, *args):
        return None

    async def scalar(self, *args):
        return None


def fake_storage(monkeypatch, module):
    engine = SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(module, "database", lambda cfg: (engine, Session))
    if hasattr(module, "status_database"):
        monkeypatch.setattr(module, "status_database", lambda cfg: (engine, Session))


def forbidden(*args, **kwargs):
    pytest.fail("A disabled legacy worker was constructed or called")


@pytest.mark.asyncio
async def test_native_product_starts_only_getgems_tasks_and_reports_paused(monkeypatch):
    import app.main as module

    fake_storage(monkeypatch, module)
    monkeypatch.setattr(module, "source_cooldown_until", AsyncMock(return_value=None))
    for name in ("TelegramAdapter", "PortalsAdapter", "TonnelAdapter"):
        cls = type(name, (), {"source": name.replace("Adapter", "").lower(), "__init__": forbidden})
        monkeypatch.setattr(module, name, cls)
    calls = []

    class Getgems:
        source = "getgems"

        def __init__(self, cfg):
            calls.append("construct_getgems")

        async def close(self):
            pass

    async def scheduled(adapter, *args):
        calls.append("schedule_" + adapter.source)
        await asyncio.Event().wait()

    async def evidence(*args):
        calls.append("getgems_evidence")
        await asyncio.Event().wait()

    monkeypatch.setattr(module, "GetgemsAdapter", Getgems)
    monkeypatch.setattr(module, "run_scheduled_collector", scheduled)
    monkeypatch.setattr(module, "run_getgems_evidence", evidence)
    for name in ("run_discovery", "run_observer", "run_reconciler", "run_value_info_enrichment"):
        monkeypatch.setattr(module, name, forbidden)
    cfg = Settings(
        _env_file=None,
        getgems_enabled=True,
        getgems_liquidity_enabled=True,
        telegram_enabled=True,
        portals_enabled=True,
        tonnel_enabled=True,
        discovery_enabled=True,
        fragment_research_enabled=True,
    )
    app = module.create_app(cfg)
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert calls == ["construct_getgems", "schedule_getgems", "getgems_evidence"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = (await client.get("/health")).json()
            assert set(health["workers"]) == {"getgems", "getgems_evidence"}
            sources = (await client.get("/health/collectors")).json()
            assert all(sources[s]["status"] == "paused" for s in ("telegram", "portals", "tonnel"))


@pytest.mark.asyncio
async def test_disabled_source_flags_do_not_construct_idle_workers(monkeypatch):
    import app.main as module

    fake_storage(monkeypatch, module)
    for name, source in (
        ("TelegramAdapter", "telegram"),
        ("PortalsAdapter", "portals"),
        ("TonnelAdapter", "tonnel"),
    ):
        monkeypatch.setattr(module, name, type(name, (), {"source": source, "__init__": forbidden}))
    monkeypatch.setattr(module, "run_scheduled_collector", forbidden)
    monkeypatch.setattr(module, "run_reconciler", AsyncMock())
    cfg = Settings(
        _env_file=None, telegram_enabled=False, portals_enabled=False, tonnel_enabled=False
    )
    app = module.create_app(cfg)
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert not any(
            t.get_name() in ("telegram", "portals", "tonnel") for t in app.state.runtime_tasks
        )


@pytest.mark.asyncio
async def test_native_liquidity_worker_survives_paused_old_learning(monkeypatch):
    import app.learning.service as module

    fake_storage(monkeypatch, module)
    calls = []

    async def native(*args):
        calls.append("native_liquidity_and_outcomes")
        await asyncio.Event().wait()

    monkeypatch.setattr(module, "run_liquidity_worker", native)
    for name in ("run_worker", "run_flip_worker", "run_sales_worker", "run_tonapi_worker"):
        monkeypatch.setattr(module, name, forbidden)
    cfg = Settings(
        _env_file=None,
        getgems_liquidity_enabled=True,
        learning_enabled=True,
        flip_research_enabled=True,
        sales_research_enabled=True,
        tonapi_enabled=False,
    )
    app = module.create_app(cfg)
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert calls == ["native_liquidity_and_outcomes"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = (await client.get("/health")).json()
        assert health["workers"] == ["getgems_liquidity"]
        assert health["learning_enabled"] is False


@pytest.mark.asyncio
async def test_native_worker_keeps_prospective_outcome_path(monkeypatch):
    from app.getgems_flow import service

    finished = asyncio.Event()

    class Guard:
        scalar = AsyncMock(return_value=True)
        commit = AsyncMock()
        execute = AsyncMock()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def outcomes(*args):
        finished.set()

    monkeypatch.setattr(service, "maybe_calibrate", AsyncMock())
    monkeypatch.setattr(service, "cycle", AsyncMock(return_value={"controls_pending": True}))
    callback = AsyncMock(side_effect=outcomes)
    monkeypatch.setattr(service, "control_outcomes", callback)
    cfg = Settings(_env_file=None, getgems_liquidity_enabled=True, learning_enabled=False)
    task = asyncio.create_task(service.run_worker(SimpleNamespace(connect=Guard), None, cfg))
    try:
        await asyncio.wait_for(finished.wait(), 2)
        callback.assert_awaited_once()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
