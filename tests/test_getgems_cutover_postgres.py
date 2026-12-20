"""Native product pause keeps seeded legacy history queryable on test PostgreSQL."""

from sqlalchemy import func, select

from app.domain import utcnow
from app.models import Listing, ListingSnapshot, MarketplaceEvidence
from app.repository import collector_status
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401


async def test_pause_status_is_read_only_and_legacy_rows_remain_queryable(seeded):  # noqa: F811
    _, sessions, cfg, _ = seeded
    cfg = cfg.model_copy(update={"getgems_liquidity_enabled": True, "getgems_enabled": True})
    async with sessions() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
        evidence_before = await s.scalar(select(func.count()).select_from(MarketplaceEvidence))
        old = (
            await s.execute(select(Listing.source, ListingSnapshot.id).join(ListingSnapshot))
        ).all()
        status = await collector_status(s, cfg, utcnow())
        for source in ("telegram", "portals", "tonnel"):
            assert status[source]["worker_state"] == "paused"
            assert status[source]["data_stale"] is None
            assert not status[source]["worker_alive"]
            assert status[source]["history_preserved"]
        assert old  # Historical native-currency observations did not disappear.
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before
        assert (
            await s.scalar(select(func.count()).select_from(MarketplaceEvidence)) == evidence_before
        )
