# ruff: noqa: F811
"""Deterministic allocation policy; source execution is never inferred."""

from datetime import timedelta
from uuid import UUID

import pytest

# Integration fixtures are explicit imports; parent runs these serially on *_test DB.
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain import utcnow
from app.value_info.priority import (
    WatchCandidate,
    choose,
    decayed_priority,
    quota_cycle,
    verified_complete_disappearance,
)
from app.value_info.repository import persist_value_info
from app.value_info.state import WatchState, WatchStateEvent, record_result, record_selection
from tests.test_official_evidence import target
from tests.test_value_info import configured, value
from tests.test_value_info_repository import storage, value_storage  # noqa: F401


def candidate(i, priority, watched=False):
    now = utcnow()
    return WatchCandidate(
        target().model_copy(update={"gift_id": UUID(int=i)}),
        priority,
        ("test",),
        None,
        now - timedelta(hours=2) if watched else None,
        (str(i),),
    )


def test_failed_old_exploration_does_not_starve_never_attempted_gift():
    from dataclasses import replace

    now = utcnow()
    failed = replace(
        candidate(1, 10),
        discovery_at=now - timedelta(days=2),
        last_attempt=now - timedelta(hours=2),
    )
    unseen = replace(candidate(2, 10), discovery_at=now - timedelta(days=1))
    selected = choose([failed, unseen], 1, allocation_index=2, quotas=(2, 1, 1))
    assert selected == [unseen.target]


@pytest.mark.integration
async def test_optional_research_capacity_failure_does_not_stop_baseline_watch(
    value_storage, monkeypatch
):
    from app.identity.repository import IdentityCapacityError
    from app.models import SystemEvent, ValueInfoAttempt
    from app.value_info import research_targets
    from app.value_info.priority import watch_targets

    async def unavailable(*args, **kwargs):
        raise IdentityCapacityError("identity_listing_capacity_exceeded")

    monkeypatch.setattr(research_targets, "research_targets", unavailable)
    _, sessions, _, identities, _ = value_storage
    async with sessions.begin() as session:
        selected = await watch_targets(session, utcnow(), 1, 100, settings=configured())
        assert len(selected) == 1 and selected[0] in identities
        event = await session.scalar(
            select(SystemEvent).where(SystemEvent.kind == "value_info_research_unavailable")
        )
        assert event.details["baseline_selection_continues"] is True
        assert await session.scalar(select(func.count()).select_from(ValueInfoAttempt)) == 0


def test_high_queue_cannot_starve_rotation_after_restarts_and_single_slot_batches():
    high = candidate(1, 95, True)
    rotate = candidate(2, 10)
    sequence = [
        choose([high, rotate], 1, allocation_index=i, quotas=(2, 1, 1))[0].gift_id for i in range(8)
    ]
    assert sequence[2] == sequence[6] == rotate.target.gift_id
    assert sequence.count(rotate.target.gift_id) == 2
    assert sequence[1] == high.target.gift_id  # repeat slot


def test_quota_configuration_changes_policy_without_changing_budget():
    assert quota_cycle((2, 1, 1)) == ("high", "repeat", "explore", "high")
    assert quota_cycle((1, 2, 3)).count("explore") == 3
    with pytest.raises(ValueError):
        quota_cycle((1, 0, 1))


def test_priority_decays_stable_and_old_events():
    assert decayed_priority(95, 0, timedelta(seconds=1), 3600) == 95
    assert decayed_priority(95, 3, timedelta(), 3600) == 50
    assert decayed_priority(95, 0, timedelta(hours=6), 3600) == 15
    assert decayed_priority(95, 20, timedelta(days=1), 3600) == 15


def test_fresh_reprice_candidate_beats_stable_decayed_candidate_in_high_lane():
    stable = candidate(1, decayed_priority(95, 4, timedelta(), 3600), True)
    repriced = candidate(2, 90, True)
    assert choose([stable, repriced], 1, quotas=(2, 1, 1))[0] == repriced.target


def test_partial_disappearance_never_becomes_urgent_or_sale():
    row = {
        "status": "missing_unconfirmed",
        "source": "telegram",
        "collection_id": "x",
        "currency": "TON",
        "run_id": "run",
    }
    key = ("run", "telegram", "x", "TON")
    assert not verified_complete_disappearance(row, {key}, {key})
    assert verified_complete_disappearance(row, {key})  # candidate only, not execution


@pytest.mark.integration
async def test_watch_state_restart_due_and_idempotent_result(value_storage):
    _, sessions, _, identities, run_id = value_storage
    at = utcnow()
    picked = WatchCandidate(identities[0], 90, ("observed_reprice",), None, None, ("42",))
    async with sessions.begin() as session:
        await record_selection(session, picked, at, None, set(), set())
    async with sessions.begin() as session:
        await persist_value_info(
            session, identities[0], value().model_copy(update={"observed_at": at}), run_id
        )
    checked = utcnow()
    async with sessions.begin() as session:
        await record_result(session, identities[0].gift_id, run_id, checked, None, configured())
    async with sessions.begin() as session:
        await record_result(
            session,
            identities[0].gift_id,
            run_id,
            checked + timedelta(minutes=1),
            None,
            configured(),
        )
    async with sessions() as session:
        state = await session.get(WatchState, identities[0].gift_id)
        assert state.details["times_checked"] == 1
        assert state.details["priority_reason"] == ["observed_reprice"]
        assert state.next_due_at == checked + timedelta(seconds=3600)
        assert state.details["previous_last_sale_currency"] == "USD"
        assert await session.scalar(select(func.count()).select_from(WatchStateEvent)) == 2
    with pytest.raises(DBAPIError):
        async with sessions.begin() as session:
            await session.execute(text("DELETE FROM value_watch_state_events"))


@pytest.mark.integration
async def test_unselected_queue_history_stable_and_readonly(value_storage):
    _, sessions, _, identities, _ = value_storage
    at = utcnow()
    item = WatchCandidate(identities[0], 10, ("bounded_historical_bootstrap",), None, None, ("42",))
    async with sessions.begin() as session:
        await record_selection(session, item, at, None, set(), set(), selected=False)
    async with sessions.begin() as session:
        await record_selection(
            session, item, at + timedelta(seconds=30), None, set(), set(), selected=False
        )
    async with sessions() as session:
        events = (await session.scalars(select(WatchStateEvent))).all()
        assert len(events) == 1
        assert events[0].details["selected"] is False
        assert events[0].details["current_priority"] == 10
        assert events[0].details["next_due_at"] == at.isoformat()


def test_research_target_confirmed_same_gift_spread_only_fresh_aligned_currency():
    from dataclasses import replace
    from decimal import Decimal

    from app.identity.engine import CONFIRMED, PROBABLE, Ask
    from app.value_info.research_targets import research_priorities

    at = utcnow()
    q = Ask(UUID(int=1), "portals", "1", "collection", 1, "TON", Decimal(2), at, at, CONFIRMED)
    other = replace(q, source="tonnel", price=Decimal(4))

    def calculate(quotes):
        return research_priorities(
            quotes, {q.gift_id}, at, 900, 300, 3, Decimal(".05"), Decimal(".2")
        )

    assert calculate([q, other])[q.gift_id][0] == 85
    assert not calculate([q, replace(other, identity_status=PROBABLE)])
    assert not calculate([q, replace(other, currency="XTR")])
    assert not calculate([q, replace(other, observed_at=at - timedelta(seconds=301))])
    assert not calculate([q, replace(other, ingested_at=at + timedelta(seconds=1))])


def test_research_comparable_quality_targets_with_existing_discount_threshold():
    from dataclasses import replace
    from decimal import Decimal

    from app.identity.engine import CONFIRMED, Ask
    from app.value_info.research_targets import research_priorities

    at = utcnow()
    target_q = Ask(
        UUID(int=1),
        "portals",
        "1",
        "c",
        1,
        "TON",
        Decimal(2),
        at,
        at,
        CONFIRMED,
        {"model": "m", "backdrop": "b", "symbol": "s"},
    )
    cohort = [
        replace(target_q, gift_id=UUID(int=i), number=i, listing_id=str(i), price=Decimal(10))
        for i in range(2, 5)
    ]
    result = research_priorities(
        [target_q] + cohort, {target_q.gift_id}, at, 900, 300, 3, Decimal(".05"), Decimal(".2")
    )
    assert result[target_q.gift_id][0] == 80
    assert "low_ask_vs_high_quality_comparable" in result[target_q.gift_id][1]
    assert "comparable_level_B" in result[target_q.gift_id][1]
    assert not research_priorities(
        [target_q] + cohort[:2], {target_q.gift_id}, at, 900, 300, 3, Decimal(".05"), Decimal(".2")
    )
    assert not research_priorities(
        [target_q] + [replace(q, currency="XTR") for q in cohort],
        {target_q.gift_id},
        at,
        900,
        300,
        3,
        Decimal(".05"),
        Decimal(".2"),
    )


def test_rotation_old_bootstrap_survives_continuous_high_priority_new_arrivals():
    from dataclasses import replace

    at = utcnow()
    old = replace(candidate(100, 10), discovery_at=at - timedelta(days=1))
    for cycle in range(4):
        newcomers = [
            replace(candidate(i, 99), discovery_at=at + timedelta(minutes=cycle))
            for i in range(1, 10)
        ]
        selected = choose([old] + newcomers, 1, allocation_index=cycle * 4 + 2, quotas=(2, 1, 1))
        assert selected == [old.target]


def test_semantic_clock_survives_refresh_and_decays_without_a_check():
    from decimal import Decimal

    from app.value_info.priority import reprice_priority, semantic_event_clock

    at = utcnow()
    prior = {"priority_event_key": "listing:TON:listed:10", "priority_event_at": at.isoformat()}
    refreshed = at + timedelta(hours=2)
    clock, changed = semantic_event_clock("listing:TON:listed:10", refreshed, prior)
    assert clock == at and not changed
    assert decayed_priority(85, 0, refreshed - clock, 3600) == 55
    clock, changed = semantic_event_clock("listing:TON:listed:7", refreshed, prior)
    assert clock == refreshed and changed
    assert reprice_priority(Decimal(10), Decimal(11)) == 85
    assert reprice_priority(Decimal(10), Decimal(7)) == 90


@pytest.mark.integration
async def test_queue_refresh_preserves_event_clock_and_records_decay(value_storage):
    from dataclasses import replace

    from app.value_info.priority import semantic_event_clock

    _, sessions, _, identities, _ = value_storage
    at = utcnow()
    item = WatchCandidate(
        identities[0],
        85,
        ("new_observed_listing",),
        None,
        None,
        ("42",),
        priority_event_key="listing:TON:listed:10",
        priority_event_at=at,
    )
    async with sessions.begin() as session:
        await record_selection(session, item, at, None, set(), set(), selected=False)
    refreshed = at + timedelta(hours=2)
    async with sessions.begin() as session:
        state = await session.get(WatchState, identities[0].gift_id)
        event_at, changed = semantic_event_clock(item.priority_event_key, refreshed, state.details)
        assert not changed
        decayed = replace(
            item,
            priority=decayed_priority(85, 0, refreshed - event_at, 3600),
            priority_event_at=event_at,
        )
        await record_selection(session, decayed, refreshed, None, set(), set(), selected=False)
    async with sessions() as session:
        state = await session.get(WatchState, identities[0].gift_id)
        assert state.observed_at == refreshed
        assert state.current_priority == 55
        assert state.details["priority_event_at"] == at.isoformat()
        assert await session.scalar(select(func.count()).select_from(WatchStateEvent)) == 2
