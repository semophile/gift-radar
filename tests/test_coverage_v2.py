"""Coverage denominators and elapsed repeat checks never imply sale or activity."""

from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.coverage import _read_coverage_reference, counts, read_coverage, router
from tests.test_sales import AT
from tests.test_sales_repository import sales_storage as sales_storage


def test_coverage_elapsed_checks_and_empty_denominators():
    polls = {"a": {"checks": 2, "first": AT, "last": AT + timedelta(hours=6)}}
    result = counts({"a", "b"}, polls, {"b"}, {"a"}, set(), set())
    assert result["total_verified_gifts"] == 2
    assert result["checked_at_least_twice"] == 1
    assert result["checked_after_1h"] == result["checked_after_6h"] == 1
    assert result["checked_after_24h"] == 0
    assert result["active_listing_gifts_with_valueinfo"] == 0
    assert result["high_priority_coverage_percent"] == 100
    assert counts(set(), {}, set(), set(), set(), set())["high_priority_coverage_percent"] is None


@pytest.mark.integration
async def test_coverage_capacity_counts_states_not_two_rows_per_state(sales_storage):
    _, sessions, cfg = sales_storage
    # One latest listing state fits the same cap even when its previous
    # observation is needed to compute repricing. Neither observation is lost.
    cfg = cfg.model_copy(update={"identity_max_rows": 1})
    async with sessions.begin() as s:
        result = await read_coverage(s, AT + timedelta(minutes=10), cfg)
    assert result["total_verified_gifts"] == 1
    assert result["valueinfo_baseline_obtained"] == 1


@pytest.mark.integration
async def test_sql_summary_equals_reference_at_each_knowledge_cutoff(sales_storage):
    _, sessions, cfg = sales_storage
    for at in (AT, AT + timedelta(minutes=10), AT + timedelta(days=1)):
        async with sessions.begin() as s:
            assert await read_coverage(s, at, cfg) == await _read_coverage_reference(s, at, cfg)


@pytest.mark.integration
async def test_summary_does_not_treat_currency_rows_as_independent_gifts(sales_storage):
    from uuid import uuid4

    from sqlalchemy import select

    from app.models import Listing, ListingSnapshot

    _, sessions, cfg = sales_storage
    async with sessions.begin() as s:
        old = await s.scalar(select(Listing))
        snap = await s.scalar(
            select(ListingSnapshot)
            .where(
                ListingSnapshot.listing_id == old.id,
                ListingSnapshot.observed_at <= AT + timedelta(minutes=10),
                ListingSnapshot.ingested_at <= AT + timedelta(minutes=10),
            )
            .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        )
        new = Listing(
            id=uuid4(),
            source=old.source,
            source_listing_id="second-currency",
            gift_id=old.gift_id,
            collection_id=old.collection_id,
            currency="XTR",
            active=True,
            last_observed_at=snap.observed_at,
        )
        s.add(new)
        await s.flush()
        s.add(
            ListingSnapshot(
                listing_id=new.id,
                run_id=snap.run_id,
                currency="XTR",
                price=100,
                status="listed",
                observed_at=snap.observed_at,
                ingested_at=snap.ingested_at,
                provenance={},
            )
        )
    async with sessions.begin() as s:
        result = await read_coverage(s, AT + timedelta(minutes=10), cfg)
        assert result == await _read_coverage_reference(s, AT + timedelta(minutes=10), cfg)
        assert result["total_verified_gifts"] == 1
        assert len(result["source_currency_scopes"]) == 2


@pytest.mark.integration
async def test_coverage_read_models_both_clocks_and_no_mutations(sales_storage):
    _, sessions, cfg = sales_storage
    async with sessions.begin() as s:
        early = await read_coverage(s, AT, cfg)
        later = await read_coverage(s, AT + timedelta(minutes=10), cfg)
    assert early["total_verified_gifts"] == 1
    assert early["valueinfo_baseline_obtained"] == 0
    assert later["valueinfo_baseline_obtained"] == 1
    assert later["checked_at_least_twice"] == 1
    assert later["checked_after_1h"] == 0
    assert later["complete_market"] is False
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with sessions() as s:
        before = await s.scalar(text("SELECT count(*) FROM listing_snapshots"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for path in ("/coverage/status", "/coverage/collections", "/coverage/errors"):
            response = await c.get(
                path, params={"as_of": (AT + timedelta(minutes=10)).isoformat(), "limit": 1}
            )
            assert response.status_code == 200
            assert response.json()["limit"] == 1
        assert (
            await c.get(
                "/coverage/status", params={"as_of": (AT + timedelta(days=999)).isoformat()}
            )
        ).status_code == 422
    async with sessions() as s:
        assert await s.scalar(text("SELECT count(*) FROM listing_snapshots")) == before


@pytest.mark.integration
async def test_coverage_cache_shared_across_pages_without_mutating_full_model(
    sales_storage, monkeypatch
):
    import app.coverage as module

    _, sessions, cfg = sales_storage
    original = module.read_coverage
    calls = []

    async def counted(s, at, cfg):
        calls.append(at)
        return await original(s, at, cfg)

    monkeypatch.setattr(module, "read_coverage", counted)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        first = await c.get("/coverage/status")
        collections = await c.get("/coverage/collections", params={"limit": 1})
        cached = await c.get("/coverage/status")
        assert first.status_code == collections.status_code == cached.status_code == 200
        assert len(calls) == 1
        assert first.json()["as_of"] == collections.json()["as_of"] == cached.json()["as_of"]
        assert len(cached.json()["collections"]) == len(first.json()["collections"])
        assert cached.json()["read_cache"]["status"] == "HIT"
        historic = await c.get("/coverage/status", params={"as_of": AT.isoformat()})
        assert historic.status_code == 200 and len(calls) == 2
        assert "read_cache" not in historic.json()


@pytest.mark.integration
async def test_queue_latest_event_keeps_both_clocks_and_one_state(sales_storage):
    from sqlalchemy import select

    from app.coverage import queue_status
    from app.models import Gift
    from app.value_info.state import WatchStateEvent

    _, sessions, cfg = sales_storage
    async with sessions.begin() as s:
        gift = await s.scalar(select(Gift))
        s.add_all(
            [
                WatchStateEvent(
                    gift_id=gift.id,
                    event_key="queue-visible",
                    observed_at=AT,
                    ingested_at=AT,
                    details={"next_due_at": AT.isoformat(), "priority_class": "P3"},
                ),
                WatchStateEvent(
                    gift_id=gift.id,
                    event_key="queue-late-commit",
                    observed_at=AT + timedelta(minutes=1),
                    ingested_at=AT + timedelta(minutes=30),
                    details={
                        "next_due_at": (AT + timedelta(hours=2)).isoformat(),
                        "priority_class": "P0",
                    },
                ),
            ]
        )
    async with sessions.begin() as s:
        early = await queue_status(s, AT + timedelta(minutes=10), cfg, 0, 10)
        late = await queue_status(s, AT + timedelta(minutes=40), cfg, 0, 10)
    assert early["queue_size"] == late["queue_size"] == 1
    assert early["items"][0]["priority_class"] == "P3"
    assert late["items"][0]["priority_class"] == "P0"
