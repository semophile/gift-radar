# ruff: noqa: F811
"""Real PostgreSQL invariants; integration runner selects a dedicated *_test DB."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.domain import OwnerGiftObservation, utcnow
from app.models import (
    CollectionSnapshot,
    CollectorRun,
    Listing,
    ListingSnapshot,
    OfficialSaleEvidence,
    OwnerObservation,
    ProviderValueSnapshot,
    Sale,
    ValueInfoAttempt,
    ValueInfoRun,
)
from app.repository import persist_cooldown
from app.value_info.priority import watch_targets
from app.value_info.repository import (
    hourly_budget_used,
    persist_owner_observation,
    persist_value_info,
    reserve_rpc,
    targets,
)
from app.value_info.worker import enrichment_once
from tests.test_official_evidence import raw_unique
from tests.test_value_info import configured, raw_value, value
from tests.test_value_info_repository import storage, value_storage  # noqa: F401

pytestmark = pytest.mark.integration


async def count(sessions, model):
    async with sessions() as s:
        return await s.scalar(select(func.count()).select_from(model))


async def test_single_target_batches_preserve_bootstrap_slots_across_restart(value_storage):
    _, sessions, _, ids, baseline_run = value_storage
    now = utcnow()
    old = now - timedelta(hours=5)
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], poll(old, no_sale=True), baseline_run, old)
    # A fresh session on every selection simulates worker restarts. Owner/value and
    # retry reservations must count as one target allocation, not three slots.
    for offset, expected in ((0, ids[0]), (1, ids[1])):
        async with sessions() as s:
            selected = await watch_targets(s, now, 1, 100)
        assert selected == [expected]
        attempt_at = old + timedelta(hours=offset + 1)
        run_id = uuid4()
        async with sessions.begin() as s:
            s.add(
                ValueInfoRun(
                    id=run_id,
                    status="ok",
                    started_at=attempt_at,
                    heartbeat_at=attempt_at,
                    ended_at=attempt_at,
                    attempted=1,
                    saved=1,
                    failed=0,
                )
            )
            await s.flush()
            for method in (
                "payments.getUniqueStarGift",
                "payments.getUniqueStarGiftValueInfo",
                "payments.getUniqueStarGiftValueInfo",
            ):
                s.add(
                    ValueInfoAttempt(
                        gift_id=expected.gift_id,
                        run_id=run_id,
                        method=method,
                        observed_at=attempt_at,
                        ingested_at=attempt_at,
                    )
                )
    async with sessions() as s:
        # Durable even slot returns to the known baseline; bootstrap was not lost.
        assert await watch_targets(s, now, 1, 100) == [ids[0]]


def poll(at, event_at=None, *, no_sale=False, fragment=False, price=2300):
    fields = (
        {"last_sale_date": None, "last_sale_price": None}
        if no_sale
        else {
            "last_sale_date": int(event_at.timestamp()) if event_at else None,
            "last_sale_price": price if event_at else None,
            "last_sale_on_fragment": fragment,
        }
    )
    return value(**fields).model_copy(update={"observed_at": at})


async def test_old_bootstrap_new_transition_once_native_ask_never_execution(value_storage):
    _, sessions, _, ids, run = value_storage
    baseline_at = utcnow() - timedelta(hours=3)
    old_at, new_at = baseline_at - timedelta(days=1), baseline_at + timedelta(hours=1)
    original = poll(baseline_at, old_at)
    fresh = poll(baseline_at + timedelta(hours=2), new_at)
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], original, run, baseline_at + timedelta(seconds=1))
    assert await count(sessions, OfficialSaleEvidence) == 0
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], fresh, run)
    async with sessions.begin() as s:
        assert not await persist_value_info(s, ids[0], fresh, run)
        later = poll(utcnow() - timedelta(minutes=1), new_at, price=2400)
        assert await persist_value_info(s, ids[0], later, run)
    async with sessions() as s:
        facts = (await s.execute(select(OfficialSaleEvidence))).scalars().all()
        assert len(facts) == 1
        fact = facts[0]
        assert fact.classification == "CONFIRMED_OFFICIAL_SALE" and fact.venue == "unknown"
        assert fact.event_at == new_at.replace(microsecond=0)
        assert fact.native_execution_price is None and fact.native_execution_currency is None
        assert fact.evidence["official_event_transition"]
        assert not fact.evidence["listing_disappearance_used_as_sale"]
        assert fact.baseline_snapshot_id != fact.provider_snapshot_id
        assert fact.ingested_at >= fact.observed_at > fact.event_at
        assert await s.scalar(select(func.count()).select_from(Sale)) == 0


@pytest.mark.parametrize("baseline_unknown", [False, True])
async def test_delayed_historical_last_sale_never_live_transition(value_storage, baseline_unknown):
    _, sessions, _, ids, run = value_storage
    baseline_at = utcnow() - timedelta(hours=3)
    historical_at = baseline_at - timedelta(hours=1)
    first = poll(baseline_at, historical_at - timedelta(days=1), no_sale=baseline_unknown)
    late = poll(baseline_at + timedelta(hours=2), historical_at)
    async with sessions.begin() as s:
        await persist_value_info(s, ids[0], first, run)
        await persist_value_info(s, ids[0], late, run)
    assert await count(sessions, OfficialSaleEvidence) == 0


async def test_known_no_sale_to_fragment_sale_after_baseline_confirms(value_storage):
    _, sessions, _, ids, run = value_storage
    baseline_at = utcnow() - timedelta(hours=3)
    event_at = baseline_at + timedelta(hours=1)
    async with sessions.begin() as s:
        await persist_value_info(
            s, ids[0], poll(baseline_at, no_sale=True), run, baseline_at + timedelta(seconds=1)
        )
        await persist_value_info(
            s, ids[0], poll(baseline_at + timedelta(hours=2), event_at, fragment=True), run
        )
    async with sessions() as s:
        fact = await s.scalar(select(OfficialSaleEvidence))
        assert fact.venue == "fragment" and fact.evidence["baseline_last_sale_at"] is None


async def test_owner_transfer_only_corroboration_key_rotation_unknown_and_asof(value_storage):
    _, sessions, _, ids, _ = value_storage
    target = ids[0]
    start = utcnow() - timedelta(hours=3)
    original = OwnerGiftObservation(
        gift_id=target.gift_id,
        telegram_slug=target.telegram_slug,
        telegram_gift_id=target.telegram_gift_id,
        collection_id="42",
        number=1,
        observed_at=start,
        owner_fingerprint="a" * 64,
        owner_fingerprint_scope="b" * 64,
    )
    changed = original.model_copy(
        update={"observed_at": start + timedelta(hours=1), "owner_fingerprint": "c" * 64}
    )
    rotated = changed.model_copy(
        update={
            "observed_at": start + timedelta(hours=2),
            "owner_fingerprint": "d" * 64,
            "owner_fingerprint_scope": "e" * 64,
        }
    )
    async with sessions.begin() as s:
        assert await persist_owner_observation(s, target, original, start + timedelta(seconds=1))
        assert not await persist_owner_observation(
            s, target, original, start + timedelta(seconds=1)
        )
        assert await persist_owner_observation(
            s, target, changed, changed.observed_at + timedelta(seconds=1)
        )
        assert await persist_owner_observation(s, target, rotated)
    async with sessions() as s:
        rows = (
            (await s.execute(select(OwnerObservation).order_by(OwnerObservation.observed_at)))
            .scalars()
            .all()
        )
        assert [r.owner_changed for r in rows] == [False, True, False]
        assert all(not r.quality["owner_change_is_sale"] for r in rows)
        assert await s.scalar(select(func.count()).select_from(OfficialSaleEvidence)) == 0
        assert await s.scalar(select(func.count()).select_from(Sale)) == 0
    with pytest.raises(ValueError, match="unverified_owner_identity"):
        async with sessions.begin() as s:
            await persist_owner_observation(s, target, original.model_copy(update={"number": 2}))


async def test_legacy_spike_budget_survives_restart_no_new_session(value_storage):
    engine, sessions, _, _, run_id = value_storage
    async with sessions.begin() as s:
        run = await s.get(ValueInfoRun, run_id)
        run.started_at = utcnow() - timedelta(minutes=5)
        run.heartbeat_at = run.ended_at = utcnow() - timedelta(minutes=4)
        run.attempted = run.saved = 20
    cfg = configured()
    adapter = TelegramAdapter(cfg)
    adapter.get_value_info = AsyncMock()
    adapter.get_owner_observation = AsyncMock()
    async with sessions() as s:
        assert await hourly_budget_used(s, utcnow()) == 20
    assert await enrichment_once(adapter, sessions, engine, cfg) == "budget_exhausted"
    adapter.get_value_info.assert_not_awaited()
    adapter.get_owner_observation.assert_not_awaited()
    assert adapter._client is None
    assert await count(sessions, ValueInfoAttempt) == 0


async def test_per_rpc_budget_failed_attempt_fairness_and_readonly_allowlist(value_storage):
    _, sessions, _, ids, run = value_storage
    async with sessions.begin() as s:
        await reserve_rpc(s, ids[0], run, "payments.getUniqueStarGift", 3)
    # A failed target now has an attempt clock, so an unattempted target goes first.
    async with sessions() as s:
        assert (await targets(s, 2))[0].gift_id == ids[1].gift_id
    for method in ("payments.getUniqueStarGiftValueInfo", "payments.getUniqueStarGiftValueInfo"):
        async with sessions.begin() as s:
            await reserve_rpc(s, ids[0], run, method, 3)
    with pytest.raises(SourceUnavailable, match="hourly budget exhausted"):
        async with sessions.begin() as s:
            await reserve_rpc(s, ids[1], run, "payments.getUniqueStarGift", 3)
    with pytest.raises(ValueError, match="watcher_method_not_read_only"):
        async with sessions.begin() as s:
            await reserve_rpc(s, ids[1], run, "payments.buyStarGift", 20)
    async with sessions() as s:
        assert await hourly_budget_used(s, utcnow()) == 3


async def test_full_watcher_same_client_strict_identity_and_rpc_ledger(value_storage, monkeypatch):
    engine, sessions, _, _, _ = value_storage
    cfg = configured()

    async def invoke(query, **kwargs):
        number = int(query.slug.rsplit("-", 1)[1])
        if query.__class__.__name__ == "GetUniqueStarGift":
            return raw_unique(id=90 + number, num=number, slug=query.slug)
        return raw_value()

    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        invoke=AsyncMock(side_effect=invoke),
        disconnect=AsyncMock(),
    )
    adapter = TelegramAdapter(cfg, client)
    monkeypatch.setattr("app.value_info.worker.asyncio.sleep", AsyncMock())
    assert await enrichment_once(adapter, sessions, engine, cfg) == "ok"
    assert await enrichment_once(adapter, sessions, engine, cfg) == "not_due"
    assert client.invoke.await_count == 4
    client.connect.assert_awaited_once()
    assert await count(sessions, ValueInfoAttempt) == 4
    assert (
        await count(sessions, OwnerObservation) == await count(sessions, ProviderValueSnapshot) == 2
    )
    assert await count(sessions, OfficialSaleEvidence) == await count(sessions, Sale) == 0
    assert await count(sessions, ListingSnapshot) == 0


async def test_shared_source_cooldown_defers_entire_watcher(value_storage):
    engine, sessions, _, _, _ = value_storage
    async with sessions.begin() as s:
        await persist_cooldown(s, "telegram", 60)
    adapter = TelegramAdapter(configured())
    assert await enrichment_once(adapter, sessions, engine, configured()) == "cooldown"
    assert adapter._client is None


@pytest.mark.parametrize("complete", [False, True])
async def test_partial_disappearance_never_priority_mass_check(value_storage, complete):
    _, sessions, _, ids, _ = value_storage
    now = utcnow()
    async with sessions.begin() as s:
        runs = [CollectorRun(source="telegram", status="ok") for _ in ids]
        s.add_all(runs)
        await s.flush()
        for i, target in enumerate(ids):
            listing = Listing(
                source="telegram",
                source_listing_id=f"synthetic-{i}",
                gift_id=target.gift_id,
                collection_id="42",
                currency="TON",
                active=i > 0,
                last_observed_at=now - timedelta(minutes=1),
            )
            s.add(listing)
            await s.flush()
            s.add(
                ListingSnapshot(
                    listing_id=listing.id,
                    run_id=runs[i].id,
                    status="missing_unconfirmed" if i == 0 else "listed",
                    currency="TON",
                    observed_at=now - timedelta(minutes=1),
                    ingested_at=now - timedelta(seconds=30),
                    price=None if i == 0 else 2,
                )
            )
            s.add(
                CollectionSnapshot(
                    source="telegram",
                    collection_id="42",
                    run_id=runs[i].id,
                    currency="TON",
                    complete=complete if i == 0 else False,
                    observed_at=now - timedelta(minutes=1, seconds=i),
                    ingested_at=now - timedelta(seconds=30),
                    metrics={},
                    quality={},
                )
            )
    async with sessions() as s:
        selected = await watch_targets(s, now, 1, 100)
        assert selected[0].gift_id == ids[0 if complete else 1].gift_id
        assert await s.scalar(select(func.count()).select_from(OfficialSaleEvidence)) == 0


async def test_new_provider_history_and_attempt_ledger_append_only(value_storage):
    _, sessions, _, ids, run = value_storage
    baseline = utcnow() - timedelta(hours=3)
    owner = OwnerGiftObservation(
        gift_id=ids[0].gift_id,
        telegram_slug=ids[0].telegram_slug,
        telegram_gift_id=ids[0].telegram_gift_id,
        collection_id="42",
        number=1,
        observed_at=baseline,
    )
    async with sessions.begin() as s:
        await persist_owner_observation(s, ids[0], owner)
        await reserve_rpc(s, ids[0], run, "payments.getUniqueStarGift", 20)
        await persist_value_info(
            s, ids[0], poll(baseline, no_sale=True), run, baseline + timedelta(seconds=1)
        )
        await persist_value_info(
            s, ids[0], poll(baseline + timedelta(hours=2), baseline + timedelta(hours=1)), run
        )
    for table in ("official_sale_evidence", "gift_owner_observations", "value_info_attempts"):
        with pytest.raises(DBAPIError):
            async with sessions.begin() as s:
                await s.execute(text(f"DELETE FROM {table}"))


@pytest.mark.parametrize("complete_currency", ["TON", "NONE"])
async def test_complete_ton_scan_cannot_promote_partial_xtr_disappearance(
    value_storage,
    complete_currency,
):
    _, sessions, _, ids, _ = value_storage
    now = utcnow()
    observed, ingested = now - timedelta(minutes=1), now - timedelta(seconds=30)
    async with sessions.begin() as s:
        run = CollectorRun(source="telegram", status="ok")
        s.add(run)
        await s.flush()
        for i, target in enumerate(ids):
            currency = "XTR" if i == 0 else "TON"
            listing = Listing(
                source="telegram",
                source_listing_id=f"synthetic-currency-{i}",
                gift_id=target.gift_id,
                collection_id="42",
                currency=currency,
                active=i > 0,
                last_observed_at=observed,
            )
            s.add(listing)
            await s.flush()
            s.add(
                ListingSnapshot(
                    listing_id=listing.id,
                    run_id=run.id,
                    status="missing_unconfirmed" if i == 0 else "listed",
                    currency=currency,
                    observed_at=observed,
                    ingested_at=ingested,
                    price=None if i == 0 else 2,
                )
            )
        s.add_all(
            [
                CollectionSnapshot(
                    source="telegram",
                    collection_id="42",
                    run_id=run.id,
                    currency=currency,
                    complete=complete,
                    observed_at=observed,
                    ingested_at=ingested,
                    metrics={},
                    quality={},
                )
                for currency, complete in ((complete_currency, True), ("XTR", False))
            ]
        )
    async with sessions() as s:
        selected = await watch_targets(s, now, 1, 100)
        assert selected[0].gift_id == ids[1].gift_id
        assert await s.scalar(select(func.count()).select_from(OfficialSaleEvidence)) == 0
