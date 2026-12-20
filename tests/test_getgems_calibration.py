from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.getgems_flow.calibration import HourCoverage, calibrate, policy_for
from app.getgems_flow.metrics import Candidate, Event

T = datetime(2026, 1, 1, tzinfo=UTC)


def run(events=(), quotes=(), coverage=(), **kw):
    return calibrate(
        tuple(f"c{i}" for i in range(123)),
        events,
        quotes,
        coverage,
        (),
        start=T,
        cutoff=T + timedelta(hours=3),
        minimum_closed_bins=2,
        minimum_distinct_assets=2,
        **kw,
    )


def sold(i, hour=0, price="10", ingestion=None):
    at = T + timedelta(hours=hour, minutes=i)
    return Event(
        str(i), str(i), "c0", str(i), "history_sold", at, at, ingestion or at, "TON", Decimal(price)
    )


def cover(hour, complete=True):
    return HourCoverage(
        "c0",
        "TON",
        T + timedelta(hours=hour),
        T + timedelta(hours=3),
        T + timedelta(hours=3),
        complete,
        f"cov{hour}",
    )


def test_registry_missing_and_zero_are_distinct():
    a = run(coverage=(cover(0),))
    assert len(a["collections"]) == 123
    assert a["collections"]["c0"]["sales_per_certified_hour"]["p50"] == 0
    assert a["collections"]["c1"]["sales_per_certified_hour"]["p50"] is None
    assert a["collections"]["c1"]["coverage_state"] == "UNKNOWN"


def test_partial_hours_not_zero_and_gaps_censor_intervals():
    a = run(events=(sold(1), sold(2, 2)), coverage=(cover(0), cover(1, False), cover(2)))
    row = a["collections"]["c0"]
    assert row["sales_per_certified_hour"]["count"] == 2
    assert row["inter_sale_seconds"]["count"] == 0
    assert row["inventory_complete"] is False


def test_no_future_ingestion_and_deterministic_id():
    event = sold(1, ingestion=T + timedelta(days=1))
    a = run(events=(event,))
    assert a["collections"]["c0"]["observed_provider_sold"] == 0
    assert a == run(events=(event,))
    assert a["evidence_ids"] == []
    assert policy_for(a, "c0") is None
    assert a["edge_tested"] is False


def test_robust_outlier_and_unknown_offers_buyers():
    rows = (sold(1), sold(2), sold(3), sold(4, price="100000"))
    a = run(events=rows, coverage=(cover(0), cover(1)))
    row = a["collections"]["c0"]
    assert row["price_distribution"]["p50"] == 10
    assert row["price_distribution"]["mad"] == 0
    assert row["buyer_diversity_known"] is None
    assert row["offer_ask_spread"] is None
    assert row["proposal"] is None
    assert "ACTIVE_OFFER_CONTEXT_UNKNOWN" in row["reasons"]


def test_currency_and_quote_causality():
    quote = Candidate("c0", "gift", "TON", Decimal(2), T, T + timedelta(days=1))
    a = run(quotes=(quote,))
    assert a["collections"]["c0"]["observed_inventory"] is None
    assert not a["quote_evidence"]


def test_proposal_explicit_and_frozen():
    from app.getgems_flow.calibration import OfferObservation

    rows = tuple(sold(i, i // 3) for i in range(1, 7))
    quotes = tuple(
        Candidate("c0", str(i), "TON", Decimal(i), T + timedelta(hours=2), T + timedelta(hours=2))
        for i in range(1, 4)
    )
    rows = tuple(Event(**{**e.__dict__, "buyer_key": f"buyer{e.asset}"}) for e in rows)
    offers = (
        OfferObservation(
            "c0", "TON", T + timedelta(hours=2), T + timedelta(hours=2), "offer1", Decimal(1), True
        ),
    )
    args = dict(
        registry=("c0",),
        events=rows,
        quotes=quotes,
        coverage=(cover(0), cover(1)),
        offers=offers,
        start=T,
        cutoff=T + timedelta(hours=3),
        minimum_closed_bins=2,
        minimum_distinct_assets=2,
    )
    artifact = calibrate(**args)
    policy = policy_for(artifact, "c0")
    assert policy is not None
    assert policy.calibration_id == artifact["calibration_id"]
    assert artifact == calibrate(**args)
    assert artifact["validation"] == "CHRONOLOGICALLY_LATER_WINDOW_REQUIRED"


def test_incomplete_window_cannot_claim_volume_complete():
    row = run(events=(sold(1),), coverage=(cover(0),))["collections"]["c0"]
    assert row["observed_priced_volume"] == 10
    assert row["volume_complete"] is False


def test_future_coverage_does_not_turn_unknown_into_zero():
    future = HourCoverage(
        "c0", "TON", T, T + timedelta(days=1), T + timedelta(days=1), True, "future"
    )
    row = run(coverage=(future,))["collections"]["c0"]
    assert row["coverage_state"] == "UNKNOWN"
    assert row["sales_per_certified_hour"]["count"] == 0


def test_mixed_currency_and_out_of_window_sales_excluded():
    event = sold(1)
    other_currency = Event(**{**event.__dict__, "currency": "XTR"})
    a = run(events=(other_currency, sold(2, -1)))
    assert a["collections"]["c0"]["observed_provider_sold"] == 0
    assert a["ranks"] == []
