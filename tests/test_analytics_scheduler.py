import asyncio
from types import SimpleNamespace

from app.config import Settings
from app.scheduler import run_scheduled_collector


async def test_scheduler_retries_failed_source_without_stopping_others(monkeypatch, capsys):
    counts = {"portals": 0, "tonnel": 0}
    finished = asyncio.Event()

    async def once(adapter, *args):
        counts[adapter.source] += 1
        if all(n >= 2 for n in counts.values()):
            finished.set()
        if adapter.source == "portals":
            raise RuntimeError("synthetic-private-exception-must-not-be-logged")
        return "partial"

    monkeypatch.setattr("app.scheduler.scheduled_once", once)
    cfg = Settings(_env_file=None, collect_interval_seconds=1)
    tasks = [
        asyncio.create_task(
            run_scheduled_collector(SimpleNamespace(source=source), None, None, cfg)
        )
        for source in counts
    ]
    try:
        await asyncio.wait_for(finished.wait(), timeout=3)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert "synthetic-private" not in capsys.readouterr().out
    assert all(n >= 2 for n in counts.values())
