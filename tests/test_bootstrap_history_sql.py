"""Historical SQL equivalence on isolated PostgreSQL; no production access."""

# Imported fixtures are injected by pytest.
# ruff: noqa: F811
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import or_, select, text, true

import app.repository as repository
from app.analytics.engine import View
from app.analytics.models import AnalyticsCapacityError
from app.learning.features import examples, frames
from app.learning.models import LearningPolicy
from app.models import (
    CollectionAlias,
    CollectionRow,
    CollectionSnapshot,
    CollectorRun,
    Gift,
    GiftAttribute,
    Listing,
    ListingSnapshot,
    Marketplace,
)
from tests.test_analytics_repository import AT, analytics_storage, seeded  # noqa: F401
from tests.test_learning import learning_data  # noqa: F401

pytestmark = pytest.mark.integration


async def test_history_batched_payload_preserves_many_gifts_and_every_observation(
    seeded, monkeypatch
):
    _, sessions, _, _ = seeded
    start, end = AT - timedelta(hours=2), AT
    first, second = start - timedelta(minutes=1), end - timedelta(minutes=1)
    gifts = [uuid4() for _ in range(257)]
    listing_ids = [uuid4() for _ in gifts]
    runs = [uuid4(), uuid4()]
    async with sessions.begin() as session:
        session.add_all(
            [
                Gift(
                    id=gift,
                    canonical_key=f"batch-boundary:{index}",
                    collection_id="42",
                    number=10000 + index,
                )
                for index, gift in enumerate(gifts)
            ]
        )
        session.add_all(
            [
                CollectorRun(id=run, source="portals", status="partial", started_at=timestamp)
                for run, timestamp in zip(runs, (first, second), strict=True)
            ]
        )
        await session.flush()
        session.add_all(
            [
                Listing(
                    id=listing,
                    source="portals",
                    source_listing_id=f"batch-boundary:{index}",
                    gift_id=gift,
                    collection_id="42",
                    currency="TON",
                    last_observed_at=second,
                )
                for index, (gift, listing) in enumerate(zip(gifts, listing_ids, strict=True))
            ]
        )
        await session.flush()
        session.add_all(
            [
                ListingSnapshot(
                    listing_id=listing,
                    run_id=run,
                    currency="TON",
                    status="listed",
                    price=Decimal(10 + tick),
                    observed_at=timestamp,
                    ingested_at=timestamp,
                    provenance={
                        "source_collection_id": "route-portals",
                        "mapping_evidence": "synthetic-proof",
                    },
                )
                for listing in listing_ids
                for tick, (run, timestamp) in enumerate(zip(runs, (first, second), strict=True))
            ]
        )
        session.add_all(
            [
                GiftAttribute(
                    gift_id=gift,
                    source="portals",
                    kind=kind,
                    source_id=kind,
                    name=f"Synthetic {kind}",
                    rarity_permille=10,
                    observed_at=first,
                    ingested_at=first,
                )
                for gift in gifts
                for kind in ("model", "backdrop", "symbol")
            ]
        )
    data, _ = await compare_readers(sessions, monkeypatch, "42", "TON", end, start)
    selected_listings = {str(value) for value in listing_ids}
    observations = [q for q in data.quotes if q.listing_id in selected_listings]
    assert len(observations) == 514
    assert Counter(q.listing_id for q in observations) == dict.fromkeys(selected_listings, 2)
    assert len({q.snapshot_id for q in observations}) == 514
    assert {q.observed_at for q in observations} == {first, second}
    selected_gifts = {str(value) for value in gifts}
    attributes = [a for a in data.attributes if a.gift_id in selected_gifts]
    assert len(attributes) == 771
    assert Counter(a.gift_id for a in attributes) == dict.fromkeys(selected_gifts, 3)

    # Cross both current-read batch boundaries; every gift still contributes
    # exactly its latest snapshot and all three causally available attributes.
    async with sessions.begin() as session:
        point = await repository.analytics_data(
            session,
            "42",
            "TON",
            end,
            compact_attributes=True,
        )
    point_quotes = [q for q in point.quotes if q.listing_id in selected_listings]
    assert len(point_quotes) == len(selected_listings)
    assert {q.observed_at for q in point_quotes} == {second}
    assert len({q.snapshot_id for q in point_quotes}) == len(selected_listings)
    assert len([a for a in point.attributes if a.gift_id in selected_gifts]) == 771
    async with sessions.begin() as session:
        with pytest.raises(AnalyticsCapacityError):
            await repository.analytics_data(
                session,
                "42",
                "TON",
                end,
                max_rows=256,
                compact_attributes=True,
            )


def legacy_ids(collection_id, currency, at, start, max_rows):
    """Independent copy of the previous broad OR/baseline-IN selection."""
    baseline = (
        select(ListingSnapshot.id)
        .where(
            ListingSnapshot.listing_id == Listing.id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= start,
            ListingSnapshot.ingested_at <= start,
        )
        .order_by(ListingSnapshot.observed_at.desc(), ListingSnapshot.ingested_at.desc())
        .limit(1)
        .correlate(Listing)
        .lateral()
    )
    carry = (
        select(baseline.c.id)
        .select_from(Listing)
        .join(baseline, true())
        .where(Listing.collection_id == collection_id)
    )
    return (
        select(ListingSnapshot.id)
        .join(Listing, Listing.id == ListingSnapshot.listing_id)
        .join(Gift, Gift.id == Listing.gift_id)
        .where(
            Listing.collection_id == collection_id,
            ListingSnapshot.currency == currency,
            ListingSnapshot.observed_at <= at,
            ListingSnapshot.ingested_at <= at,
            or_(
                ListingSnapshot.observed_at > start,
                ListingSnapshot.ingested_at > start,
                ListingSnapshot.id.in_(carry),
            ),
        )
        .order_by(ListingSnapshot.observed_at, ListingSnapshot.id)
        .limit(max_rows + 1)
    )


async def compare_readers(sessions, monkeypatch, collection, currency, end, start):
    optimized = repository._historical_snapshot_ids
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        left = list(await session.scalars(optimized(collection, currency, end, start, 100000)))
        right = list(await session.scalars(legacy_ids(collection, currency, end, start, 100000)))
        assert len(left) == len(right) and set(left) == set(right)
        actual = await repository.analytics_data(
            session, collection, currency, end, start, 100000, compact_attributes=True
        )
    with monkeypatch.context() as patch:
        patch.setattr(repository, "_historical_snapshot_ids", legacy_ids)
        async with sessions.begin() as session:
            await session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            expected = await repository.analytics_data(
                session, collection, currency, end, start, 100000, compact_attributes=False
            )
    assert actual == expected
    return actual, expected


async def test_history_sql_clock_boundaries_tombstones_currencies_and_capacity(seeded, monkeypatch):
    _, sessions, _, fixture = seeded
    q = fixture.quotes[0]
    start, end = AT - timedelta(minutes=10), AT
    ids = {}
    async with sessions.begin() as session:
        for name, observed, ingested, currency, status in (
            ("exact_start", start, start, "TON", "listed"),
            ("late_ingestion", start - timedelta(seconds=1), end, "TON", "listed"),
            ("observed_window", end, start, "TON", "listed"),
            ("tombstone", end, end, "TON", "missing_unconfirmed"),
            ("future_ingestion", start, end + timedelta(microseconds=1), "TON", "listed"),
            ("future_observation", end + timedelta(microseconds=1), start, "TON", "listed"),
            ("other_currency", end, end, "XTR", "listed"),
        ):
            run, listing, snap = uuid4(), uuid4(), uuid4()
            session.add(CollectorRun(id=run, source=q.source, status="partial"))
            session.add(
                Listing(
                    id=listing,
                    source=q.source,
                    source_listing_id=name,
                    gift_id=UUID(q.gift_id),
                    collection_id="42",
                    currency=currency,
                    last_observed_at=end,
                )
            )
            await session.flush()
            session.add(
                ListingSnapshot(
                    id=snap,
                    listing_id=listing,
                    run_id=run,
                    currency=currency,
                    status=status,
                    price=Decimal(7),
                    observed_at=observed,
                    ingested_at=ingested,
                )
            )
            ids[name] = str(snap)
    data, _ = await compare_readers(sessions, monkeypatch, "42", "TON", end, start)
    selected = {q.snapshot_id for q in data.quotes}
    assert {
        ids[k] for k in ("exact_start", "late_ingestion", "observed_window", "tombstone")
    } <= selected
    assert (
        not {ids[k] for k in ("future_ingestion", "future_observation", "other_currency")}
        & selected
    )
    async with sessions.begin() as session:
        with pytest.raises(AnalyticsCapacityError):
            await repository.analytics_data(session, "42", "TON", end, start, max_rows=1)
    empty, _ = await compare_readers(sessions, monkeypatch, "missing", "TON", end, start)
    assert not empty.quotes and not empty.attributes and not empty.scans


async def test_history_sql_equivalent_causal_frames_and_all_horizons(
    analytics_storage, learning_data, monkeypatch
):
    _, sessions, _ = analytics_storage
    origin = min(q.observed_at for q in learning_data.quotes)

    def clock(value):
        return origin + (value - origin) * 12  # deterministic 79-hour history

    end = clock(max(q.observed_at for q in learning_data.quotes))
    proof_at = origin + timedelta(hours=8)
    conflict_at = origin + timedelta(hours=39, seconds=1)
    async with sessions.begin() as session:
        session.add_all([Marketplace(id=s, name=s) for s in ("portals", "tonnel")])
        session.add(CollectionRow(id="42", name="Synthetic"))
        await session.flush()
        session.add_all(
            [
                CollectionAlias(
                    source=s,
                    source_collection_id=s,
                    collection_id="42",
                    mapping_evidence="proof",
                    created_at=proof_at if s == "tonnel" else origin,
                )
                for s in ("portals", "tonnel")
            ]
        )
        gifts = {q.gift_id: q for q in learning_data.quotes}
        session.add_all(
            [
                Gift(id=UUID(key), canonical_key=key, collection_id="42", number=q.number)
                for key, q in gifts.items()
            ]
        )
        runs = {q.run_id: q for q in learning_data.quotes}
        session.add_all(
            [
                CollectorRun(id=UUID(key), source=q.source, status="partial")
                for key, q in runs.items()
            ]
        )
        await session.flush()
        listings = {q.listing_id: q for q in learning_data.quotes}
        session.add_all(
            [
                Listing(
                    id=UUID(key),
                    source=q.source,
                    source_listing_id=q.source_listing_id,
                    gift_id=UUID(q.gift_id),
                    collection_id="42",
                    currency="TON",
                    active=False,
                    last_observed_at=end,
                )
                for key, q in listings.items()
            ]
        )
        await session.flush()
        session.add_all(
            [
                ListingSnapshot(
                    id=UUID(q.snapshot_id),
                    listing_id=UUID(q.listing_id),
                    run_id=UUID(q.run_id),
                    currency="TON",
                    status="listed",
                    price=q.price,
                    observed_at=clock(q.observed_at),
                    ingested_at=clock(q.ingested_at),
                    provenance={"source_collection_id": q.source, "mapping_evidence": "proof"},
                )
                for q in learning_data.quotes
            ]
        )
        first = next(iter(gifts))
        session.add_all(
            [
                GiftAttribute(
                    gift_id=UUID(a.gift_id),
                    source=a.source,
                    kind=a.kind,
                    name=a.name,
                    source_id=a.kind,
                    rarity_permille=a.rarity_permille,
                    observed_at=clock(a.observed_at),
                    ingested_at=clock(a.ingested_at),
                )
                for a in learning_data.attributes
                if not (
                    a.gift_id == first
                    and a.source == "tonnel"
                    and a.kind == "model"
                    and clock(a.observed_at) == origin + timedelta(hours=39)
                )
            ]
        )
        session.add_all(
            [
                CollectionSnapshot(
                    source=s.source,
                    collection_id="42",
                    currency="TON",
                    complete=False,
                    run_id=UUID(s.run_id),
                    metrics={},
                    quality={},
                    observed_at=clock(s.observed_at),
                    ingested_at=clock(s.ingested_at),
                )
                for s in learning_data.scans
            ]
        )
        session.add(
            GiftAttribute(
                gift_id=UUID(first),
                source="tonnel",
                kind="model",
                source_id="late-conflict",
                name="Mismatch",
                observed_at=origin + timedelta(hours=39),
                ingested_at=conflict_at,
            )
        )
    data, original = await compare_readers(sessions, monkeypatch, "42", "TON", end, origin)
    policy = LearningPolicy()
    for cutoff in (proof_at - timedelta(seconds=1), proof_at, conflict_at, end):
        assert frames(data, "42", "TON", cutoff, policy) == frames(
            original, "42", "TON", cutoff, policy
        )
        assert View(data, "42", "TON", cutoff).attrs == View(original, "42", "TON", cutoff).attrs
    before = View(data, "42", "TON", proof_at - timedelta(seconds=1))
    assert not any(before.verified(q) for q in before.quotes if q.source == "tonnel")
    assert frames(data, "42", "TON", conflict_at, policy)[1]["attribute_conflicting_gifts"] == 1
    for horizon in (3600, 21600, 86400):
        actual, diagnostics = examples(data, "42", "TON", end, horizon, policy)
        expected = examples(original, "42", "TON", end, horizon, policy)
        assert (actual, diagnostics) == expected
        assert actual
        assert all(
            row.target_at <= end and row.target_at == row.frame.as_of + timedelta(seconds=horizon)
            for row in actual
        )


@pytest.mark.parametrize("compact", [False, True])
async def test_historical_attributes_capacity_refuses_dense_history_without_truncation(
    seeded, compact
):
    _, sessions, _, fixture = seeded
    q = fixture.quotes[0]
    async with sessions.begin() as session:
        session.add_all(
            [
                GiftAttribute(
                    gift_id=UUID(q.gift_id),
                    source=q.source,
                    kind="model",
                    source_id=f"dense-{index}",
                    name=f"Historical model {index}",
                    observed_at=AT - timedelta(days=2, seconds=index),
                    ingested_at=AT - timedelta(days=2, seconds=index),
                )
                for index in range(80)
            ]
        )
    async with sessions.begin() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        with pytest.raises(AnalyticsCapacityError, match="analytics_capacity_exceeded"):
            await repository.analytics_data(
                session,
                "42",
                "TON",
                AT,
                AT - timedelta(minutes=10),
                max_rows=64,
                compact_attributes=compact,
            )
