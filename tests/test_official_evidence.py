"""Synthetic official evidence: no user accounts, network calls or real transfers."""

import asyncio
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from pydantic import SecretStr
from pyrogram.raw import types

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.domain import ProviderGiftValue, ProviderReportedLastSale, VerifiedValueTarget, utcnow
from app.value_info.evidence import official_transition
from app.value_info.priority import (
    WatchCandidate,
    choose,
    price_bin,
    verified_complete_disappearance,
)
from tests.test_value_info import configured, raw_value, value


def target():
    return VerifiedValueTarget(
        gift_id=UUID(int=1),
        telegram_slug="SyntheticGift-1",
        telegram_gift_id="91",
        collection_id="42",
        number=1,
    )


def raw_unique(**changes):
    fields = dict(
        id=91,
        gift_id=42,
        slug="SyntheticGift-1",
        num=1,
        title="Synthetic Gift",
        attributes=[
            types.StarGiftAttributeModel(
                name="Synthetic",
                document=types.DocumentEmpty(id=7),
                rarity=types.StarGiftAttributeRarity(permille=25),
            )
        ],
        availability_issued=1,
        availability_total=10,
        owner_id=types.PeerUser(user_id=70001),
        owner_name="synthetic-private-name",
        resell_amount=[types.StarsTonAmount(amount=2500000000)],
        offer_min_stars=50,
    )
    fields.update(changes)
    return types.payments.UniqueStarGift(
        gift=types.StarGiftUnique(**fields), chats=[], users=[types.UserEmpty(id=70001)]
    )


def test_unique_identity_owner_privacy_native_ask_is_only_discrete_ask():
    adapter = TelegramAdapter(configured())
    owner = adapter._owner_observation(raw_unique(), target())
    assert owner.gift_id == target().gift_id and owner.number == 1
    assert len(owner.owner_fingerprint) == len(owner.owner_fingerprint_scope) == 64
    assert owner.native_asks == ({"currency": "TON", "raw_price": "2500000000", "price": "2.5"},)
    assert owner.offers_possible is True
    payload = owner.model_dump_json()
    for absent in ("70001", "synthetic-private-name", "owner_address", "users", "wallet"):
        assert absent not in payload
    same = adapter._owner_observation(raw_unique(), target())
    changed = adapter._owner_observation(
        raw_unique(owner_id=types.PeerUser(user_id=70002)), target()
    )
    assert same.owner_fingerprint == owner.owner_fingerprint
    assert changed.owner_fingerprint != owner.owner_fingerprint
    assert changed.owner_fingerprint_scope == owner.owner_fingerprint_scope


def test_owner_identity_matches_db_canonical_lowercase_slug_and_preserves_canonical_output():
    # persist_batch stores lower-case canonical slugs, while MTProto returns display casing.
    canonical = target().model_copy(update={"telegram_slug": "syntheticgift-1"})
    adapter = TelegramAdapter(configured())
    observation = adapter._owner_observation(raw_unique(slug="SyntheticGift-1"), canonical)
    assert observation.telegram_slug == canonical.telegram_slug
    assert observation.telegram_gift_id == canonical.telegram_gift_id
    assert observation.collection_id == canonical.collection_id
    assert observation.number == canonical.number
    for changes in ({"slug": "DifferentGift-1"}, {"id": 92}, {"gift_id": 43}, {"num": 2}):
        with pytest.raises(SourceUnavailable, match="Malformed Telegram unique gift evidence"):
            adapter._owner_observation(raw_unique(**changes), canonical)


@pytest.mark.parametrize(
    "changes",
    [
        {"id": 92},
        {"gift_id": 43},
        {"slug": "OtherGift-1"},
        {"num": 2},
        {"id": True},
        {"num": True},
        {"id": -1},
        {"resell_amount": [types.StarsTonAmount(amount=-1)]},
        {"resell_amount": [types.StarsTonAmount(amount=1), types.StarsTonAmount(amount=2)]},
        {"owner_address": "x" * 257},
    ],
)
def test_wrong_gift_or_malformed_raw_data_has_safe_error(changes):
    with pytest.raises(SourceUnavailable) as caught:
        TelegramAdapter(configured())._owner_observation(raw_unique(**changes), target())
    assert str(caught.value) == "Malformed Telegram unique gift evidence"
    assert caught.value.parse_stage in {
        "identity",
        "owner",
        "attributes",
        "native_asks",
        "canonical",
    }
    assert caught.value.__suppress_context__


def test_owner_key_rotation_is_detectable_and_unknown_owner_remains_unknown():
    adapter = TelegramAdapter(configured())
    first = adapter._owner_observation(raw_unique(), target())
    cfg = configured()
    cfg.telegram_session_string = SecretStr("synthetic-other-key")
    second = TelegramAdapter(cfg)._owner_observation(raw_unique(), target())
    assert first.owner_fingerprint_scope != second.owner_fingerprint_scope
    missing = adapter._owner_observation(
        raw_unique(owner_id=None, owner_name="display-only"), target()
    )
    assert missing.owner_fingerprint is None and missing.owner_fingerprint_scope is None
    address = adapter._owner_observation(
        raw_unique(owner_id=None, owner_address="synthetic-wallet"), target()
    )
    assert "synthetic-wallet" not in address.model_dump_json()


def test_only_new_sale_after_previous_observation_confirms_event():
    now = utcnow() - timedelta(minutes=1)
    baseline = now - timedelta(hours=2)
    old_event = baseline - timedelta(days=1)
    fresh_event = baseline + timedelta(hours=1)
    fresh = value().model_copy(
        update={
            "observed_at": now,
            "last_sale": ProviderReportedLastSale(
                occurred_at=fresh_event, price_minor=2500, venue="not_fragment"
            ),
        }
    )
    assert official_transition(baseline, baseline + timedelta(seconds=1), old_event, fresh)
    assert official_transition(baseline, baseline + timedelta(seconds=1), None, fresh)
    old = fresh.model_copy(
        update={"last_sale": fresh.last_sale.model_copy(update={"occurred_at": old_event})}
    )
    assert not official_transition(baseline, baseline, old_event, old)
    assert not official_transition(baseline, baseline, None, old)
    assert not official_transition(baseline, now + timedelta(seconds=1), old_event, fresh)
    assert not official_transition(now, now, old_event, fresh)
    assert not official_transition(baseline, baseline, fresh_event, fresh)
    assert not official_transition(
        baseline, baseline, old_event, fresh.model_copy(update={"last_sale": None})
    )
    # No listing/owner/disappearance parameter exists to manufacture a sale.


def test_deterministic_synthetic_transition_fixture():
    fixture = json.loads(
        Path("tests/fixtures/official-sale-evidence.json").read_text(encoding="utf-8")
    )
    for item in fixture["polls"]:
        assert (
            official_transition(
                datetime.fromisoformat(fixture["baseline_observed_at"]),
                datetime.fromisoformat(fixture["baseline_ingested_at"]),
                datetime.fromisoformat(fixture["baseline_last_sale_at"]),
                ProviderGiftValue.model_validate(item["value"]),
            )
            == item["expected_live_transition"]
        )
    assert fixture["native_execution_price"] is fixture["native_execution_currency"] is None


async def test_rpc_budget_callback_counts_retries_without_disconnecting_shared_client():
    cfg = configured()
    cfg.max_retries = 1
    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        invoke=AsyncMock(side_effect=[TimeoutError(), raw_value()]),
        disconnect=AsyncMock(),
    )
    adapter = TelegramAdapter(cfg, client)
    reserve = AsyncMock()
    assert (
        await adapter.get_value_info("SyntheticGift-1", before_invoke=reserve)
    ).currency == "USD"
    assert reserve.await_count == client.invoke.await_count == 2
    client.disconnect.assert_not_awaited()
    decline = AsyncMock(side_effect=SourceUnavailable("Value info hourly budget exhausted"))
    with pytest.raises(SourceUnavailable, match="hourly budget exhausted"):
        await adapter.get_value_info("SyntheticGift-1", before_invoke=decline)
    assert client.invoke.await_count == 2
    client.disconnect.assert_not_awaited()


async def test_identity_and_value_rpc_share_same_session_and_serialized_call_lock():
    active = peak = 0

    async def invoke(query, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return raw_unique() if query.__class__.__name__ == "GetUniqueStarGift" else raw_value()

    client = SimpleNamespace(
        connect=AsyncMock(return_value=True), invoke=invoke, disconnect=AsyncMock()
    )
    adapter = TelegramAdapter(configured(), client)
    await asyncio.gather(
        adapter.get_owner_observation(target()), adapter.get_value_info("SyntheticGift-1")
    )
    assert peak == 1
    client.connect.assert_awaited_once()


def test_bounded_stratified_selection_revisits_prior_baselines_and_failed_fairness():
    now = utcnow()
    candidates = []
    for i, cohort in ((1, "collection-a"), (2, "collection-a"), (3, "collection-b")):
        candidates.append(
            WatchCandidate(
                target().model_copy(update={"gift_id": UUID(int=i)}),
                62,
                ("bootstrap",),
                None,
                None,
                (cohort, "ordinary", "TON", "below_5"),
            )
        )
    revisit = WatchCandidate(
        target().model_copy(update={"gift_id": UUID(int=4)}),
        92,
        ("repriced",),
        now - timedelta(hours=2),
        now - timedelta(hours=3),
        ("watched",),
    )
    selected = choose(candidates + [revisit], 3)
    assert selected[0].gift_id == revisit.target.gift_id
    assert {t.gift_id for t in selected[1:]} == {UUID(int=1), UUID(int=3)}
    failed = candidates[0]
    failed = WatchCandidate(
        failed.target, failed.priority, failed.reasons, now, None, failed.stratum
    )
    assert choose([failed, candidates[1]], 1)[0].gift_id == candidates[1].target.gift_id
    assert len(choose(candidates, 1)) == 1
    assert price_bin(None) == "unknown" and price_bin(Decimal("100000")) == "above_1000"


def test_bootstrap_collection_balance_survives_single_slot_batches():
    candidates = [
        WatchCandidate(
            target().model_copy(update={"gift_id": UUID(int=i)}),
            62,
            ("bootstrap",),
            None,
            None,
            (cohort,),
        )
        for i, cohort in ((1, "oversampled"), (2, "undersampled"))
    ]
    assert choose(
        candidates, 1, allocation_index=1, cohort_coverage={"oversampled": 40, "undersampled": 1}
    ) == [candidates[1].target]


def test_complete_disappearance_requires_matching_currency_or_empty_none_scope():
    row = {
        "status": "missing_unconfirmed",
        "run_id": "run",
        "source": "telegram",
        "collection_id": "42",
        "currency": "XTR",
    }
    assert not verified_complete_disappearance(row, {("run", "telegram", "42", "TON")})
    assert verified_complete_disappearance(row, {("run", "telegram", "42", "XTR")})
    assert verified_complete_disappearance(row, {("run", "telegram", "42", "NONE")})
    assert not verified_complete_disappearance(row, {("other", "telegram", "42", "XTR")})
    assert not verified_complete_disappearance(
        {**row, "status": "listed"}, {("run", "telegram", "42", "XTR")}
    )
    assert not verified_complete_disappearance(
        row, {("run", "telegram", "42", "NONE")}, {("run", "telegram", "42", "XTR")}
    )
    assert verified_complete_disappearance(
        row, {("run", "telegram", "42", "NONE")}, {("run", "telegram", "42", "TON")}
    )
