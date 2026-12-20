"""Synthetic native provider-flow contracts; no credentials, DB, API or runtime."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from app.getgems_flow.metrics import (
    Candidate,
    DecisionPolicy,
    Event,
    amount,
    decide,
    distribution,
    latest,
    project,
)

AT = datetime(2026, 10, 19, 12, tzinfo=UTC)


def event(n=1, **changes):
    return replace(
        Event(
            str(n),
            str(n),
            "native-collection",
            f"native-nft-{n}",
            "history_sold",
            AT - timedelta(minutes=n),
            AT - timedelta(seconds=2),
            AT - timedelta(seconds=1),
            "TON",
            D(10),
            attributes=(("model", "Courage"), ("backdrop", "Blue")),
            attributes_known_at=AT - timedelta(seconds=1),
        ),
        **changes,
    )


def policy():
    return DecisionPolicy("synthetic-measured-policy", 2, 2, D("0.1"), 300)


def candidate(**changes):
    return replace(
        Candidate(
            "native-collection",
            "candidate",
            "TON",
            D(5),
            AT - timedelta(seconds=2),
            AT - timedelta(seconds=1),
            model="Courage",
            backdrop="Blue",
        ),
        **changes,
    )


def view(rows):
    return project(tuple(rows), "native-collection", "TON", AT, minimum_sample=2)


def test_native_sold_is_valid_flow_not_independent_execution():
    rows = [
        event(1),
        event(2),
        event(3, kind="history_cancelSale"),
        event(4, kind="history_transfer"),
        event(5, kind="history_luckyBuy"),
    ]
    value = view(rows)
    assert value["windows"]["1h"]["sales_count"] == 2
    assert value["windows"]["1h"]["volume"] == 20
    assert value["windows"]["1h"]["execution_confirmed"] is False
    assert value["event_counts"]["history_cancelSale"] == 1
    assert value["coverage"]["complete"] is False


def test_corrections_deduplicate_latest_causally_known_version():
    old = event()
    correction = replace(
        old, evidence_id="correction", price=D(15), ingested_at=AT - timedelta(microseconds=1)
    )
    future = replace(
        correction, evidence_id="future", price=D(99), ingested_at=AT + timedelta(seconds=1)
    )
    assert latest((old, correction, future), AT) == (correction,)
    assert view([old, correction, future])["windows"]["1h"]["volume"] == 15
    assert old.price == 10


@pytest.mark.parametrize("field", ["event_at", "observed_at", "ingested_at"])
def test_all_three_clocks_exclude_future(field):
    fields = {field: AT + timedelta(seconds=1)}
    if field == "observed_at":
        fields["ingested_at"] = AT + timedelta(seconds=2)
    assert not latest((event(**fields),), AT)


def test_windows_currency_and_partial_prices():
    rows = [
        event(1),
        event(2, event_at=AT - timedelta(hours=2)),
        event(3, event_at=AT - timedelta(days=2)),
        event(4, currency="GTON", price=None),
        event(5, price=None),
    ]
    value = view(rows)
    assert [value["windows"][w]["sales_count"] for w in ("10m", "1h", "6h", "24h", "7d")] == [
        2,
        2,
        3,
        3,
        4,
    ]
    assert value["windows"]["1h"]["volume"] is None
    assert value["windows"]["1h"]["known_priced_volume"] == 10
    assert value["windows"]["1h"]["buyers"]["unique_known"] is None


def test_currency_units_never_guessed_or_renamed():
    assert amount({"currency": "TON", "priceNano": "1250000000", "price": "1.25"}) == (
        "TON",
        D("1.25"),
        "TON_NANO_CONTRACT",
    )
    assert amount({"currency": "GTON", "price": "10"}) == ("GTON", None, "UNKNOWN_PRICE_UNIT")
    assert (
        amount({"currency": "TON", "priceNano": "1000000000", "price": "2"})[2]
        == "PRICE_UNIT_CONFLICT"
    )
    assert amount({"currency": "TON", "priceNano": "NaN"})[1] is None


def test_robust_distribution_extreme_ask_does_not_move_median():
    value = distribution([D(10), D(10), D(11), D(12), D(100000)])
    assert value["p50"] == 11 and value["mad"] == 1


def test_metadata_causality_and_separate_cohorts():
    value = view([event(1), event(2), event(3, attributes_known_at=AT + timedelta(seconds=1))])
    assert value["cohorts"]["model"]["Courage"]["sales_count"] == 2
    assert value["cohorts"]["backdrop"]["Blue"]["sales_count"] == 2
    exact = next(iter(value["cohorts"]["model_backdrop"].values()))
    assert exact["sales_count"] == 2 and exact["status"] == "AVAILABLE"
    assert view([event()])["cohorts"]["model"]["Courage"]["status"] == "INSUFFICIENT_HISTORY"


def test_known_pseudonyms_never_invent_unknown_buyers():
    value = view([event(1, buyer_key="hash-a"), event(2, buyer_key="hash-a"), event(3)])
    buyers = value["windows"]["1h"]["buyers"]
    assert buyers["unique_known"] == 1 and buyers["unknown_events"] == 1
    assert buyers["largest_known_share"] == 1


def test_liquidity_is_checked_before_discount_or_missing_context():
    result = decide(candidate(ask=D("0.001")), (event(),), AT, policy())
    assert result.decision == "SKIP"
    assert result.reasons == ("INSUFFICIENT_COLLECTION_LIQUIDITY",)
    assert result.discount is None and result.funnel[-1][0] == "COLLECTION_LIQUIDITY"


def test_stale_candidate_cannot_signal():
    result = decide(
        candidate(observed_at=AT - timedelta(hours=1)), (event(1), event(2)), AT, policy()
    )
    assert result.reasons == ("STALE_OR_FUTURE_LISTING",)


def test_buy_side_unknown_and_falling_trend_fail_closed():
    rows = (
        event(1, price=D(5)),
        event(2, price=D(5)),
        event(3, event_at=AT - timedelta(minutes=80)),
        event(4, event_at=AT - timedelta(minutes=90)),
    )
    assert decide(candidate(), rows, AT, policy()).reasons == ("BUY_SIDE_DEMAND_UNKNOWN",)
    value = decide(candidate(), rows, AT, policy(), buy_side_verified=True)
    assert value.reasons == ("FALLING_OR_UNKNOWN_PRICE_TREND",)
    assert value.discount is None


def test_decision_immutable_and_future_corrections_cannot_change_it():
    rows = (
        event(1),
        event(2),
        event(3, event_at=AT - timedelta(minutes=80)),
        event(4, event_at=AT - timedelta(minutes=90)),
    )
    checks = dict(
        buy_side_verified=True,
        competition_checked=True,
        fee_fields_verified=True,
        concentration_checked=True,
    )
    value = decide(candidate(), rows, AT, policy(), **checks)
    assert value.decision == "LIQUID_WATCH" and value.discount == D("0.5")
    assert value.evidence_ids == ("4", "3", "2", "1")
    assert value.execution_confirmed is False and value.paper_only
    with pytest.raises(FrozenInstanceError):
        value.decision = "BUY"
    future = event(9, ingested_at=AT + timedelta(seconds=1))
    assert decide(candidate(), (*rows, future), AT, policy(), **checks) == value


def test_no_implicit_thresholds_and_bounded_input():
    with pytest.raises(ValueError, match="calibration"):
        DecisionPolicy("", 2, 2, D("0.1"), 300)
    with pytest.raises(ValueError, match="capacity"):
        latest((event(),), AT, limit=0)
