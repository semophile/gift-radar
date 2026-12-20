"""Explicit research runner must preserve source history and refuse artifact rewrites."""

from datetime import timedelta

import pytest
from sqlalchemy import event, func, select

from app.models import ListingSnapshot, OfficialSaleEvidence, ProviderValueSnapshot
from app.sales.run import research_once, save_report
from tests.test_sales import AT
from tests.test_sales_repository import sales_storage as sales_storage

pytestmark = pytest.mark.integration


async def test_real_read_models_to_immutable_shadow_report(sales_storage, tmp_path):
    engine, sessions, cfg = sales_storage
    models = (ListingSnapshot, OfficialSaleEvidence, ProviderValueSnapshot)

    async def counts():
        async with sessions() as session:
            return tuple(
                [await session.scalar(select(func.count()).select_from(m)) for m in models]
            )

    writes = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "TRUNCATE")):
            writes.append(statement.split()[0])

    before = await counts()
    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        report = await research_once(sessions, cfg, "42", "TON", AT + timedelta(minutes=8))
        repeat = await research_once(sessions, cfg, "42", "TON", AT + timedelta(minutes=8))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert report == repeat
    assert report.status == "INSUFFICIENT_HISTORY"
    assert report.horizons[0]["positive_labels"] == 0  # no mature 1h target yet
    assert not writes
    assert before == await counts()
    path = tmp_path / "shadow-report.json"
    save_report(path, report)
    save_report(path, repeat)
    with pytest.raises(ValueError, match="already_exists"):
        save_report(path, report.model_copy(update={"as_of": AT + timedelta(minutes=9)}))
    assert not list(tmp_path.glob("*.session"))
