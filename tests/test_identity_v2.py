"""Exact identity, provenance clocks, robust hierarchy, and append-only evidence contracts."""

# ruff: noqa: F811

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.identity.api import router
from app.identity.engine import (
    CONFIRMED,
    CONFLICT,
    PROBABLE,
    Ask,
    attribute_conflicts,
    classify,
    comparable_levels,
    spreads,
)
from app.identity.models import IdentityEvidence
from app.identity.repository import asks, public_url, reconcile, status_totals
from app.models import Listing, ListingSnapshot, SystemEvent
from tests.test_sales import AT
from tests.test_sales_repository import sales_storage  # noqa: F401


def quote(**changes):
    base = Ask(
        uuid4(),
        "telegram",
        "123:TON",
        "42",
        1,
        "TON",
        Decimal(10),
        AT,
        AT,
        CONFIRMED,
        {"model": "M", "backdrop": "B", "symbol": "S"},
    )
    return replace(base, **changes)


def test_same_model_is_not_identity_and_different_collection_number_is_not_identity():
    a = quote()
    b = quote(source="portals", collection_id="99", number=1)
    assert a.attributes == b.attributes
    assert spreads([a, b], AT) == []
    assert spreads([a, replace(b, collection_id=a.collection_id)], AT) == []


@pytest.mark.parametrize("kind", ["model", "backdrop", "symbol"])
def test_conflicting_attributes_are_conflict(kind):
    attrs = {"telegram": {kind: "one"}, "portals": {kind: "two"}}
    conflicts = attribute_conflicts(attrs)
    assert (
        classify(
            verified_mapping=True, official_slug=True, collection_verified=True, conflicts=conflicts
        )[0]
        == CONFLICT
    )


def test_missing_attributes_are_not_invented_and_case_whitespace_are_semantic_equal():
    assert (
        attribute_conflicts(
            {"telegram": {"model": " Big Cat "}, "portals": {"model": "big   cat"}, "tonnel": {}}
        )
        == []
    )


def test_probable_is_never_automatically_promoted_or_actionable():
    assert (
        classify(
            verified_mapping=False, official_slug=False, collection_verified=True, conflicts=[]
        )[0]
        == PROBABLE
    )
    a = quote()
    b = replace(a, source="portals", identity_status=PROBABLE, price=Decimal(9))
    assert spreads([a, b], AT) == []
    assert (
        classify(
            verified_mapping=True,
            official_slug=True,
            collection_verified=True,
            conflicts=[],
            prior_conflict=True,
        )[0]
        == CONFLICT
    )


def test_confirmed_same_gift_spread_is_not_execution_and_not_arbitrage():
    a = quote()
    b = replace(a, source="portals", price=Decimal(8))
    result = spreads([a, b], AT)
    assert len(result) == 1
    assert result[0]["raw_spread"] == "2"
    assert result[0]["percentage_spread"] == "25.00"
    assert result[0]["status"] == "OBSERVED_SAME_GIFT_SPREAD"
    assert result[0]["potentially_executable"] is False
    assert result[0]["fees"] is None


def test_stale_or_skewed_sources_are_not_simultaneous():
    a = quote()
    b = replace(a, source="portals", observed_at=AT - timedelta(seconds=301))
    assert spreads([a, b], AT)[0]["status"] == "STALE_CROSS_SOURCE_COMPARISON"
    assert (
        spreads([a, replace(b, observed_at=AT)], AT + timedelta(seconds=901))[0]["status"]
        == "STALE_CROSS_SOURCE_COMPARISON"
    )


def test_double_clocks_and_currency_separation():
    a = quote()
    b = replace(a, source="portals", currency="XTR")
    assert spreads([a, b], AT) == []
    assert spreads([a, replace(b, currency="TON", ingested_at=AT + timedelta(seconds=1))], AT) == []


def test_only_allowlisted_public_identity_urls_export():
    assert public_url("https://t.me/nft/Synthetic-1")
    assert public_url("https://fragment.com/gift/synthetic-1")
    assert public_url("https://t.me/nft/Synthetic-1?token=private") is None
    assert public_url("https://user:secret@fragment.com/gift/synthetic-1") is None
    assert public_url("https://evil.test/gift/synthetic-1") is None


def test_confirmed_but_conflicting_quotes_are_not_spread():
    a = quote()
    b = replace(a, source="portals", attributes={"model": "different"})
    assert spreads([a, b], AT) == []


def test_comparable_hierarchy_is_separate_robust_and_not_trading_score():
    target = quote()
    values = [quote(price=Decimal(p)) for p in (9, 10, 11, 100000)]
    values.append(replace(target, source="portals", price=Decimal(8)))
    levels = comparable_levels(target, values, AT)
    assert [row["level"] for row in levels] == list("ABCDEF")
    assert levels[0]["sample_size"] == 1
    assert levels[1]["outlier_count"] == 1
    assert Decimal(levels[1]["median_ask_proxy"]) == 10
    assert Decimal(levels[1]["raw_median"]) == Decimal("10.5")
    assert all(row["strong_underpricing_claim"] is False for row in levels)
    assert "profit" in levels[1]["quality_basis"]


def test_source_agreement_is_price_agreement_not_merely_source_count():
    target = quote()
    baseline = [
        quote(price=Decimal(10)),
        quote(price=Decimal(11)),
        quote(source="portals", price=Decimal(10)),
        quote(source="portals", price=Decimal(11)),
    ]
    aligned = comparable_levels(target, baseline, AT)[1]
    skewed = [replace(q, price=q.price * 4) if q.source == "portals" else q for q in baseline]
    disagreement = comparable_levels(target, skewed, AT)[1]
    assert Decimal(aligned["quality_components"]["source_agreement"]) == 1
    assert Decimal(disagreement["quality_components"]["source_agreement"]) < 1
    old = comparable_levels(
        target, [replace(q, observed_at=AT - timedelta(seconds=450)) for q in baseline], AT
    )[1]
    assert Decimal(old["quality_components"]["freshness"]) == Decimal(".5")


def test_stale_partial_skew_penalize_quality_and_missing_attributes_never_fallback_exact():
    target = quote()
    values = [quote(observed_at=AT - timedelta(seconds=1000)), quote(attributes={})]
    levels = comparable_levels(target, values, AT)
    assert levels[1]["sample_size"] == 0
    assert levels[1]["stale_ratio"] == "1"
    assert levels[-1]["sample_size"] == 1
    assert Decimal(levels[-1]["quality_components"]["partial_scan"]) == Decimal(".5")


@pytest.mark.integration
async def test_reconciliation_retries_append_only_and_both_clocks(sales_storage):
    _, sessions, _ = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        before = await session.scalar(select(func.count()).select_from(ListingSnapshot))
        first = await reconcile(session, at, at)
    assert first["created"] > 0
    async with sessions.begin() as session:
        repeat = await reconcile(session, at, at)
        assert repeat["created"] == 0
        assert await session.scalar(select(func.count()).select_from(ListingSnapshot)) == before
        assert await asks(
            session, AT
        )  # Price observation exists, identity decision is not yet known.
        assert all(q.identity_status != CONFIRMED for q in await asks(session, AT))
    with pytest.raises(DBAPIError):
        async with sessions.begin() as session:
            await session.execute(text("UPDATE identity_evidence SET status = 'UNRESOLVED'"))


@pytest.mark.integration
async def test_get_routes_are_read_only_paginated_and_private_owner_absent(sales_storage):
    _, sessions, cfg = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        await reconcile(session, at, at)
        evidence = (await session.scalars(select(IdentityEvidence))).all()
        gid = evidence[0].canonical_gift_id
        count = await session.scalar(select(func.count()).select_from(IdentityEvidence))
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in [
            "/identity/status",
            "/identity/conflicts",
            f"/identity/canonical/{gid}",
            "/cross-market/same-gift",
            "/cross-market/spreads",
        ]:
            response = await client.get(path, params={"as_of": at.isoformat()})
            assert response.status_code == 200
            assert "owner_fingerprint" not in response.text
        timeline = (await client.get(f"/identity/canonical/{gid}", params={"limit": 1})).json()
        assert len(timeline["items"]) == 1
        assert timeline["next_offset"] == 1
        future = await client.get(
            "/identity/status", params={"as_of": (AT + timedelta(days=10000)).isoformat()}
        )
        assert future.status_code == 422
    async with sessions.begin() as session:
        assert await session.scalar(select(func.count()).select_from(IdentityEvidence)) == count


@pytest.mark.integration
async def test_identity_status_aggregates_beyond_global_capacity_and_keeps_clocks(
    sales_storage, monkeypatch
):
    from app.identity import repository

    _, sessions, cfg = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        await reconcile(session, at, at)
        totals = await status_totals(session, at)
        assert totals["counts"][CONFIRMED] > 0
        assert not (await status_totals(session, AT))["counts"]
        history = await session.scalar(select(func.count()).select_from(ListingSnapshot))
        assert (await reconcile(session, at, at, collection_id="42"))["created"] == 0
    monkeypatch.setattr(repository, "LIMIT", 0)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.get("/identity/status", params={"as_of": at.isoformat()})
        assert result.status_code == 200
        assert result.json()["confirmed_mappings"] == totals["counts"][CONFIRMED]
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ListingSnapshot)) == history


@pytest.mark.integration
async def test_current_status_cache_never_replaces_explicit_asof(sales_storage, monkeypatch):
    import app.identity.api as api

    _, sessions, cfg = sales_storage
    calls = []
    original = api.status_totals

    async def counted(s, at):
        calls.append(at)
        return await original(s, at)

    monkeypatch.setattr(api, "status_totals", counted)
    app = FastAPI()
    app.include_router(router(sessions, cfg))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = await client.get("/identity/status")
        cached = await client.get("/identity/status")
        assert first.status_code == cached.status_code == 200
        assert len(calls) == 1
        assert first.json()["as_of"] == cached.json()["as_of"]
        assert cached.json()["read_cache"]["status"] == "HIT"
        historic = await client.get("/identity/status", params={"as_of": AT.isoformat()})
        assert historic.status_code == 200 and len(calls) == 2
        assert "read_cache" not in historic.json()
        assert calls[-1] == AT


@pytest.mark.integration
async def test_currency_partitions_and_fragment_path_never_fake_confirmation(sales_storage):
    _, sessions, _ = sales_storage
    at = AT + timedelta(days=1)
    async with sessions.begin() as session:
        listing = await session.scalar(select(Listing))
        original = await session.scalar(
            select(ListingSnapshot).order_by(ListingSnapshot.observed_at)
        )
        assert listing and original
        session.add(
            ListingSnapshot(
                listing_id=listing.id,
                run_id=original.run_id,
                status="listed",
                currency="XTR",
                price=Decimal(1000),
                raw_price=Decimal(1000),
                observed_at=AT + timedelta(seconds=10),
                ingested_at=AT + timedelta(seconds=10),
                listing_url="https://t.me/nft/Synthetic-1",
                provenance={},
            )
        )
        session.add(
            SystemEvent(
                kind="fragment_research_observation",
                source="fragment",
                observed_at=AT,
                ingested_at=AT,
                details={
                    "source_quote_proxies": [
                        {
                            "source_subject": "/gift/synthetic-1",
                            "reported_ask_proxy": "5",
                            "currency": "TON",
                        }
                    ]
                },
            )
        )
    async with sessions.begin() as session:
        await reconcile(session, at, at)
        quotes = await asks(session, at)
        assert {q.currency for q in quotes} == {"TON", "XTR"}
        assert all(q.identity_status == CONFIRMED for q in quotes)
        fragment = await session.scalar(
            select(IdentityEvidence).where(IdentityEvidence.source == "fragment")
        )
        assert fragment and fragment.status == PROBABLE
        assert fragment.identity_evidence["execution_confirmed"] is False
        assert fragment.identity_evidence["canonical_mapping_verified"] is False


@pytest.mark.integration
async def test_identity_heads_match_history_with_late_decisions_and_nullable_subjects(
    sales_storage,
):
    _, sessions, _ = sales_storage
    async with sessions.begin() as session:
        for index, (observed, ingested, status) in enumerate(
            [
                (AT, AT, CONFIRMED),
                (AT + timedelta(hours=1), AT + timedelta(hours=3), CONFLICT),
                (AT - timedelta(hours=1), AT + timedelta(hours=4), PROBABLE),
            ]
        ):
            session.add(
                IdentityEvidence(
                    source="synthetic",
                    source_gift_id="head-test",
                    source_listing_id=None,
                    currency=None,
                    origin_id=f"head-{index}",
                    identity_version="synthetic-v1",
                    status=status,
                    observed_at=observed,
                    ingested_at=ingested,
                    identity_evidence={},
                )
            )
            await session.flush()
        count = await session.scalar(select(func.count()).select_from(IdentityEvidence))
        for at in [
            AT - timedelta(days=1),
            AT,
            AT + timedelta(hours=2),
            AT + timedelta(hours=3),
            AT + timedelta(hours=5),
        ]:
            projected = await status_totals(session, at)
            reference = await status_totals(session, at, use_projection=False)
            assert projected == reference
        latest = await status_totals(session, AT + timedelta(hours=5))
        assert latest["counts"][CONFLICT] == 1
        assert await session.scalar(select(func.count()).select_from(IdentityEvidence)) == count
