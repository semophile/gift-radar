"""Deterministic truth-layer fixtures: observations and transfers never become receipts."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.analytics.models import AttributeFact, Dataset, QuoteFact, ScanFact
from app.sales.lifecycle import execution_price, reconstruct
from app.sales.metrics import attribute_premiums, executable_value, liquidity
from app.sales.models import (
    ExecutionProof,
    OfficialSaleFact,
    OwnerFact,
    ProviderFact,
    SalePolicy,
    SalesDataset,
)

AT = datetime(2026, 1, 1, tzinfo=UTC)


def quote(minutes=0, status="listed", price="10", gift="gift-1", currency="TON", **extra):
    observed = AT + timedelta(minutes=minutes)
    return QuoteFact(
        listing_id=f"listing-{gift}",
        source_listing_id=f"source-{gift}",
        gift_id=gift,
        collection_id="42",
        number=1,
        source="telegram",
        currency=currency,
        status=status,
        price=Decimal(price) if price is not None else None,
        observed_at=observed,
        ingested_at=observed,
        listed_at=None,
        run_id=f"run-{minutes}-{gift}",
        identity_verified=True,
        identity_verified_at=observed,
        snapshot_id=f"snapshot-{minutes}-{gift}",
        **extra,
    )


def data(quotes=(), *, complete=True, sales=(), owners=(), values=()):
    return SalesDataset(
        analytics=Dataset(
            quotes=tuple(quotes),
            scans=tuple(
                ScanFact(
                    collection_id=q.collection_id,
                    source=q.source,
                    currency=q.currency,
                    run_id=q.run_id,
                    observed_at=q.observed_at,
                    ingested_at=q.ingested_at,
                    complete=complete,
                )
                for q in quotes
            ),
        ),
        sales=tuple(sales),
        owners=tuple(owners),
        values=tuple(values),
    )


def sale(**extra):
    values = dict(
        id="sale-1",
        gift_id="gift-1",
        collection_id="42",
        event_at=AT + timedelta(minutes=10),
        observed_at=AT + timedelta(minutes=11),
        ingested_at=AT + timedelta(minutes=12),
        currency="USD",
        price_minor=1000,
        venue="fragment",
    )
    values.update(extra)
    return OfficialSaleFact(**values)


def receipt(**extra):
    values = dict(
        listing_id="listing-gift-1",
        receipt_id="verified-synthetic-receipt",
        receipt_source="synthetic-readonly-receipt",
        event_at=AT + timedelta(minutes=10),
        observed_at=AT + timedelta(minutes=11),
        ingested_at=AT + timedelta(minutes=12),
        price=Decimal("10"),
        currency="TON",
        fixed_price_receipt_verified=True,
        offer_or_auction_excluded=True,
        directly_linked_to_gift_and_listing=True,
    )
    values.update(extra)
    return ExecutionProof(**values)


def test_historical_last_sale_is_not_new_sale_and_fiat_is_separate():
    historical = ProviderFact(
        id="poll-1",
        gift_id="gift-1",
        collection_id="42",
        observed_at=AT,
        ingested_at=AT,
        currency="USD",
        estimates={"floor_price_minor": 500},
        reported_sale_event_at=AT - timedelta(days=1),
        reported_sale_price_minor=1000,
    )
    result = liquidity(data([quote()], values=[historical]), AT)
    assert result["confirmed_sales_count"] == 0
    assert result["provider_fiat_anchors"][0]["last_sale_event_age_seconds"] == 86400
    assert result["provider_fiat_anchors"][0]["ask_to_last_sale_gap"] is None
    assert result["current_ask_median_proxy_by_currency"] == {"TON": Decimal("10")}


@pytest.mark.parametrize("complete,expected", [(False, False), (True, True)])
def test_disappearance_partial_or_complete_never_sale(complete, expected):
    dataset = data([quote(), quote(5, "missing_unconfirmed", None)], complete=complete)
    lifecycle = reconstruct(dataset, AT + timedelta(minutes=6))[0]
    assert ("UNLISTED_AMBIGUOUS" in lifecycle.classifications) is expected
    assert lifecycle.confirmed_sale_ids == ()
    assert liquidity(dataset, AT + timedelta(minutes=6))["confirmed_sales_count"] == 0
    if not complete:
        assert lifecycle.current_listing_state == "OBSERVED_LISTED"
        assert lifecycle.last_seen_at == AT
        assert lifecycle.last_observation_age_seconds == 360


@pytest.mark.parametrize("complete_currency", ["TON", "XTR"])
@pytest.mark.parametrize("reverse_scans", [False, True])
def test_same_run_currency_scans_do_not_overwrite_completeness(complete_currency, reverse_scans):
    quotes = []
    scans = []
    for currency in ("TON", "XTR"):
        for minute, status in ((0, "listed"), (5, "missing_unconfirmed")):
            q = quote(
                minute,
                status,
                "10" if status == "listed" else None,
                gift=f"gift-{currency}",
                currency=currency,
            ).model_copy(update={"run_id": f"shared-run-{minute}"})
            quotes.append(q)
            scans.append(
                ScanFact(
                    collection_id=q.collection_id,
                    source=q.source,
                    currency=currency,
                    run_id=q.run_id,
                    observed_at=q.observed_at,
                    ingested_at=q.ingested_at,
                    complete=minute == 0 or currency == complete_currency,
                )
            )
    if reverse_scans:
        scans.reverse()
    dataset = SalesDataset(analytics=Dataset(quotes=tuple(quotes), scans=tuple(scans)))
    results = {life.currency: life for life in reconstruct(dataset, AT + timedelta(minutes=6))}
    for currency, life in results.items():
        if currency == complete_currency:
            assert life.current_listing_state == "MISSING_UNCONFIRMED"
            assert "UNLISTED_AMBIGUOUS" in life.classifications
        else:
            assert life.current_listing_state == "OBSERVED_LISTED"
            assert "ACTIVE_CENSORED" in life.classifications
            assert "UNLISTED_AMBIGUOUS" not in life.classifications
            assert life.known_partial_scan and life.last_seen_at == AT
        assert life.confirmed_sale_ids == ()


def test_empty_none_scan_fallback_cannot_override_explicit_partial_currency_scan():
    present, missing = quote(), quote(5, "missing_unconfirmed", None)
    none_scan = ScanFact(
        collection_id="42",
        source="telegram",
        currency="NONE",
        run_id=missing.run_id,
        observed_at=missing.observed_at,
        ingested_at=missing.ingested_at,
        complete=True,
    )
    baseline = data([present, missing], complete=False)
    generic = baseline.model_copy(
        update={"analytics": Dataset(quotes=(present, missing), scans=(none_scan,))}
    )
    assert (
        reconstruct(generic, AT + timedelta(minutes=6))[0].current_listing_state
        == "MISSING_UNCONFIRMED"
    )
    exact_partial = generic.model_copy(
        update={
            "analytics": Dataset(
                quotes=(present, missing), scans=(*baseline.analytics.scans, none_scan)
            )
        }
    )
    life = reconstruct(exact_partial, AT + timedelta(minutes=6))[0]
    assert life.current_listing_state == "OBSERVED_LISTED"
    assert "UNLISTED_AMBIGUOUS" not in life.classifications


def test_shared_run_other_collection_complete_scan_does_not_prove_absence():
    present, missing = quote(), quote(5, "missing_unconfirmed", None)
    unrelated = ScanFact(
        collection_id="43",
        source="telegram",
        currency="TON",
        run_id=missing.run_id,
        observed_at=missing.observed_at,
        ingested_at=missing.ingested_at,
        complete=True,
    )
    dataset = SalesDataset(analytics=Dataset(quotes=(present, missing), scans=(unrelated,)))
    life = reconstruct(dataset, AT + timedelta(minutes=6))[0]
    assert life.current_listing_state == "OBSERVED_LISTED"
    assert "UNLISTED_AMBIGUOUS" not in life.classifications


def test_absence_inherits_prior_immutable_identity_but_never_future_verification():
    missing = quote(5, "missing_unconfirmed", None).model_copy(
        update={
            "identity_verified": False,
            "identity_verified_at": None,
        }
    )
    lifecycle = reconstruct(data([quote(), missing]), AT + timedelta(minutes=6))[0]
    assert lifecycle.current_listing_state == "MISSING_UNCONFIRMED"
    unknown = quote().model_copy(update={"identity_verified_at": AT + timedelta(hours=1)})
    assert reconstruct(data([unknown, missing]), AT + timedelta(minutes=6)) == ()


def test_owner_change_or_transfer_is_only_corroboration():
    owner = OwnerFact(
        id="owner-1",
        gift_id="gift-1",
        slug="Gift-1",
        observed_at=AT + timedelta(minutes=1),
        ingested_at=AT + timedelta(minutes=1),
        owner_changed=True,
    )
    lifecycle = reconstruct(data([quote()], owners=[owner]), AT + timedelta(minutes=2))[0]
    assert "OWNER_CHANGED" in lifecycle.classifications
    assert lifecycle.confirmed_sale_ids == ()
    assert "owner_change_may_be_transfer_or_gift_not_sale" in lifecycle.events[0].limitations


def test_relisting_and_repricing_do_not_create_second_sale():
    dataset = data(
        [
            quote(),
            quote(5, price="9"),
            quote(11, "missing_unconfirmed", None),
            quote(15, price="9"),
        ],
        sales=[sale(), sale()],
    )
    lifecycle = reconstruct(dataset, AT + timedelta(minutes=16))[0]
    assert lifecycle.relisting_count == 1 and lifecycle.repricing_count == 1
    assert lifecycle.confirmed_sale_ids == ("sale-1",)
    assert liquidity(dataset, AT + timedelta(minutes=16))["confirmed_sales_count"] == 1


@pytest.mark.parametrize("minutes,visible", [(10, False), (11, False), (12, True)])
def test_sale_knowledge_clock_prevents_future_leakage(minutes, visible):
    dataset = data([quote()], sales=[sale()])
    result = liquidity(dataset, AT + timedelta(minutes=minutes))
    assert result["confirmed_sales_count"] == int(visible)


def test_late_listing_and_owner_ingestion_do_not_leak():
    later = quote(3, price="7").model_copy(update={"ingested_at": AT + timedelta(hours=2)})
    owner = OwnerFact(
        id="owner-late",
        gift_id="gift-1",
        slug="Gift-1",
        observed_at=AT,
        ingested_at=AT + timedelta(hours=2),
        owner_changed=True,
    )
    lifecycle = reconstruct(data([quote(), later], owners=[owner]), AT + timedelta(minutes=5))[0]
    assert lifecycle.listing_price == 10 and lifecycle.owner_change_count == 0


def test_fresh_poll_does_not_refresh_sale_event_recency():
    old = AT - timedelta(days=3)
    value = ProviderFact(
        id="poll",
        gift_id="gift-1",
        collection_id="42",
        observed_at=AT,
        ingested_at=AT,
        currency="USD",
        estimates={},
        reported_sale_event_at=old,
        reported_sale_price_minor=1000,
    )
    now = AT + timedelta(hours=7)
    result = liquidity(data([quote()], values=[value]), now)
    assert result["provider_fiat_anchors"][0]["stale"] is True
    assert result["provider_fiat_anchors"][0]["last_sale_event_age_seconds"] == 284400
    assert "STALE_OBSERVATION" in reconstruct(data([quote()]), now)[0].classifications


@pytest.mark.parametrize(
    "proof",
    [
        None,
        receipt(offer_or_auction_excluded=False),
        receipt(fixed_price_receipt_verified=False),
        receipt(directly_linked_to_gift_and_listing=False),
        receipt(listing_id="different-listing"),
        receipt(currency="XTR"),
    ],
)
def test_stable_asks_offers_and_auctions_are_not_execution_price(proof):
    assert (
        execution_price(
            sale(receipt=proof), [quote(), quote(5)], AT + timedelta(minutes=12), SalePolicy()
        )
        is None
    )


def test_strict_fixed_price_receipt_can_confirm_native_price_only_for_linked_listing():
    dataset = data([quote(), quote(5)], sales=[sale(receipt=receipt())])
    lifecycle = reconstruct(dataset, AT + timedelta(minutes=12))[0]
    assert "CONFIRMED_LISTING_EXECUTION" in lifecycle.classifications
    executed = next(
        e for e in lifecycle.events if e.classification == "CONFIRMED_LISTING_EXECUTION"
    )
    assert executed.native_execution_price == 10 and executed.native_execution_currency == "TON"
    assert liquidity(dataset, AT + timedelta(minutes=12))["confirmed_listing_executions"] == 1


def test_price_change_stale_ask_or_late_receipt_reject_execution():
    s = sale(receipt=receipt())
    assert (
        execution_price(
            s, [quote(), quote(5, price="11")], AT + timedelta(minutes=12), SalePolicy()
        )
        is None
    )
    assert execution_price(s, [quote(), quote(5)], AT + timedelta(minutes=11), SalePolicy()) is None
    assert (
        execution_price(
            s, [quote(), quote(5)], AT + timedelta(minutes=12), SalePolicy(stale_after_seconds=10)
        )
        is None
    )


def test_censored_active_is_not_a_guaranteed_negative_and_small_cohorts_are_unknown():
    result = liquidity(data([quote()], complete=False), AT)
    assert result["active_censored_listings"] == 1
    assert all(
        r["observed_confirmed_sale_fraction_lower_bound"] is None for r in result["sale_through"]
    )
    assert "no_verified_negative_labels_from_discrete_observations" in result["limitations"]


def test_sale_through_right_censors_immature_gifts_and_never_claims_probability():
    quotes = [quote(gift=f"gift-{i}") for i in range(20)]
    quotes.append(quote(120, gift="young"))
    dataset = data(quotes, sales=[sale(gift_id="gift-1")], complete=False)
    result = liquidity(dataset, AT + timedelta(minutes=120), SalePolicy(minimum_sample=20))
    hour = result["sale_through"][0]
    assert hour["mature_observed_gifts"] == 20 and hour["right_censored_gifts"] == 1
    assert hour["observed_confirmed_sale_fraction_lower_bound"] == Decimal(".05")
    assert "not_sale_probability" in hour["basis"]
    assert result["sale_through"][1]["status"] == "INSUFFICIENT_HISTORY"


def test_executable_value_and_attribute_premiums_cannot_mix_fiat_and_ton():
    dataset = data([quote()], sales=[sale()])
    result = executable_value(dataset, AT + timedelta(minutes=12), "TON")
    assert result["status"] == "UNAVAILABLE"
    assert all(h["estimate"] is None and h["exit_probability"] is None for h in result["horizons"])
    assert attribute_premiums(dataset, AT + timedelta(minutes=12), "TON")["premiums"] == []


def test_metrics_are_deterministic_zero_mutation_and_counts_respect_asof():
    future = ProviderFact(
        id="future",
        gift_id="gift-1",
        collection_id="42",
        observed_at=AT + timedelta(hours=1),
        ingested_at=AT + timedelta(hours=1),
        currency="USD",
        estimates={},
    )
    dataset = data([quote()], sales=[sale()], values=[future])
    before = dataset.model_dump_json()
    one = executable_value(dataset, AT, "TON")
    assert one == executable_value(dataset, AT, "TON")
    assert one["horizons"][0]["evidence_count"] == 0
    assert dataset.model_dump_json() == before


def test_attribute_ask_proxy_separated_and_small_confirmed_sale_cohort_is_unavailable():
    quotes = [quote(gift=f"gift-{i}", price="10" if i < 3 else "20") for i in range(6)]
    attrs = tuple(
        AttributeFact(
            gift_id=q.gift_id,
            source="telegram",
            kind="model",
            name="Plain" if i < 3 else "Rare",
            rarity_permille=None,
            observed_at=AT,
            ingested_at=AT,
        )
        for i, q in enumerate(quotes)
    )
    dataset = data(quotes).model_copy(
        update={"analytics": Dataset(quotes=tuple(quotes), attributes=attrs)}
    )
    result = attribute_premiums(dataset, AT, "TON", SalePolicy(minimum_sample=3))
    assert result["status"] == "INSUFFICIENT_HISTORY"
    assert len(result["premiums"]) == 2
    for row in result["premiums"]:
        assert row["shrunk_native_sale_premium_fraction"] is None
        assert row["ask_premium_fraction_proxy"] is not None
        assert row["confirmed_native_gifts"] == 0
    assert attribute_premiums(dataset, AT, "XTR")["premiums"] == []
