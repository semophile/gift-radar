"""Fixed synthetic observations: quality and asks, never inferred sales."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.analytics.engine import View, stddev
from app.analytics.history import history
from app.analytics.models import AnalyticsCapacityError, Dataset, Filters, Policy

AT = datetime(2026, 10, 10, 12, tzinfo=UTC)
D = Decimal


@pytest.fixture
def data():
    return Dataset.model_validate_json(
        Path("tests/fixtures/analytics-observations.json").read_text(encoding="utf-8")
    )


def target(data, source="portals", number=1, currency="TON"):
    return next(
        q
        for q in reversed(data.quotes)
        if q.source == source and q.number == number and q.currency == currency
    )


def view(data, **kwargs):
    return View(data, "42", "TON", AT, **kwargs)


def series(data, **kwargs):
    return history(
        data,
        "42",
        "TON",
        AT,
        AT - timedelta(seconds=600),
        Policy(),
        Filters(gift_id=target(data).gift_id),
        windows=(600,),
        **kwargs,
    ).series[0]


def test_current_floor_counts_attributes_and_unknowns(data):
    result = view(data).current()
    assert result.floor.value == D(80)
    assert result.listing_count_observed.value == 8
    assert result.unique_gifts_observed.value == 4
    assert result.stale_listing_count.value == 1
    assert result.median_ask_proxy.value == D(105)
    assert result.market_complete is False
    assert {s.source: s.floor.value for s in result.sources} == {
        "portals": D(80),
        "tonnel": D(100),
        "telegram": D(120),
    }
    assert len(result.gift_floors) == 4 and len(result.attribute_floors) == 3
    assert all(m.value is None and m.confidence.score == 0 for m in result.unknown.values())
    assert result.dispersion_stddev.value == stddev(
        list(map(D, (80, 100, 110, 120, 100, 105, 120)))
    )


def test_partial_scan_keeps_previous_unseen_listing(data):
    scans = tuple(
        s.model_copy(update={"run_id": "new-empty", "observed_at": AT, "ingested_at": AT})
        for s in data.scans
        if s.observed_at == AT - timedelta(seconds=60)
    )
    result = view(data.model_copy(update={"scans": scans})).current()
    assert result.floor.value == 80 and result.market_complete is False
    assert result.sources[0].best_ask.carried_from_previous_scan
    assert "partial_or_unknown_scan" in result.floor.confidence.reasons


def test_both_clocks_future_and_late_ingestion_excluded(data):
    assert all(q.number not in (6, 7, 8, 9) for q in view(data).quotes)
    earlier = View(data, "42", "TON", AT - timedelta(seconds=601)).current()
    assert earlier.sources[1].floor.value is None


def test_tombstone_replaces_price_without_inferred_sale(data):
    assert not any(q.number == 8 for q in view(data).quotes)
    before = View(data, "42", "TON", AT - timedelta(seconds=40))
    assert any(q.number == 8 for q in before.quotes)
    assert before.current().unknown["realized_price"].value is None


def test_currency_and_collection_separation(data):
    result = View(data, "42", "XTR", AT).current()
    assert result.floor.value == 500
    assert result.sources[0].status == "missing"
    assert View(data, "43", "TON", AT).current().floor.value == D("0.1")
    assert result.unknown["fx"].value is None


def test_gift_and_attribute_filters(data):
    result = view(data, filters=Filters(gift_id=target(data).gift_id)).current()
    assert result.listing_count_observed.value == 3
    assert result.unique_gifts_observed.value == 1
    assert view(data, filters=Filters(model="Unknown")).current().floor.value is None
    assert view(data, filters=Filters(model="Ruby", backdrop="Black")).current().floor.value == 80


def test_stale_excluded_and_missing_source_visible(data):
    result = View(data, "42", "TON", AT + timedelta(seconds=1000)).current()
    assert result.floor.value is None
    assert all(s.status == "stale" for s in result.sources)
    absent = data.model_copy(
        update={
            "quotes": tuple(q for q in data.quotes if q.source != "tonnel"),
            "scans": tuple(s for s in data.scans if s.source != "tonnel"),
        }
    )
    assert view(absent).current().sources[1].status == "missing"
    assert view(absent).comparison().spreads[0].difference.value is None


def test_exact_stale_boundary(data):
    q = target(data)
    assert not View(data, "42", "TON", q.observed_at + timedelta(seconds=900)).stale(q)
    assert View(data, "42", "TON", q.observed_at + timedelta(seconds=900, microseconds=1)).stale(q)


def test_signed_cross_market_spreads(data):
    spreads = view(data).comparison().spreads
    assert [s.difference.value for s in spreads] == [D(20), D(40), D(20)]
    assert spreads[0].relative_difference.value == D("0.25")
    assert all(s.same_gift for s in spreads)
    replacement = target(data, "tonnel").model_copy(update={"price": D(40)})
    changed = data.model_copy(update={"quotes": (*data.quotes, replacement)})
    # Same timestamp is not a new observation: replace the immutable fact in this scenario.
    changed = changed.model_copy(
        update={
            "quotes": tuple(replacement if q == target(data, "tonnel") else q for q in data.quotes)
        }
    )
    assert view(changed).comparison().spreads[0].difference.value == -40


def test_noncontemporaneous_sources_do_not_produce_spread(data):
    changed = data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(
                    update={
                        "observed_at": AT - timedelta(seconds=500),
                        "ingested_at": AT - timedelta(seconds=500),
                    }
                )
                if q.source == "tonnel"
                else q
                for q in data.quotes
            )
        }
    )
    spread = view(changed).comparison().spreads[0]
    assert spread.difference.value is None and spread.difference.reason == "source_time_skew"


def test_identity_proof_available_only_after_mapping_time(data):
    changed = data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"identity_verified_at": AT + timedelta(seconds=1)})
                if q.source == "portals"
                else q
                for q in data.quotes
            )
        }
    )
    result = view(changed).current()
    assert result.sources[0].floor.value == 80
    assert result.floor.value == 100
    assert view(changed).comparison().spreads[0].difference.value is None


def test_attribute_future_observation_and_ingestion_do_not_leak(data):
    q = target(data)
    attr = next(
        a
        for a in data.attributes
        if a.gift_id == q.gift_id and a.source == "portals" and a.kind == "model"
    )
    future = attr.model_copy(update={"name": "Future", "observed_at": AT + timedelta(seconds=1)})
    late = attr.model_copy(
        update={
            "name": "Late",
            "observed_at": q.observed_at,
            "ingested_at": AT + timedelta(seconds=1),
        }
    )
    changed = data.model_copy(update={"attributes": (*data.attributes, future, late)})
    assert view(changed).ask(q).attributes["model"].name == "Ruby"


def test_confidence_formula_bounded_partial_and_sample(data):
    v = view(data)
    q = target(data)
    score = v.confidence([q])
    assert score.score == D("0.85") * D("0.1") * (D(1) - D(60) / 1800) * D("0.5")
    assert score.basis == "data_quality_proxy" and not score.calibrated_probability
    complete = data.model_copy(
        update={"scans": tuple(s.model_copy(update={"complete": True}) for s in data.scans)}
    )
    assert abs(view(complete).confidence([q]).score - score.score * 2) < D("1e-25")
    assert abs(v.confidence([q, q]).score - score.score) < D("1e-25")
    assert v.confidence([q, target(data, number=2)]).score > score.score
    assert View(data, "42", "TON", AT + timedelta(seconds=100)).confidence([q]).score < score.score
    assert v.confidence([]).score == 0


def test_comparables_exclude_self_and_duplicate_sources(data):
    result = view(data).comparable(target(data).listing_id)
    assert result.level == "model_backdrop_symbol"
    assert len(result.comparables) == 3
    assert len({c.gift_id for c in result.comparables}) == 3
    assert result.target.gift_id not in {c.gift_id for c in result.comparables}
    assert result.estimate_ask_proxy.value == 110
    assert result.discount_fraction_proxy.value == D(30) / 110
    assert result.attribute_premium_ratio_proxy.value == 1
    assert result.rarity_matched_ask_proxy.value == 110
    assert result.calibrated_rarity_premium.value is None


def test_comparable_fallback_explicit_penalty_and_no_signal(data):
    q = target(data)
    changed = data.model_copy(
        update={
            "attributes": tuple(
                a.model_copy(update={"name": "Other"}) if a.gift_id == q.gift_id else a
                for a in data.attributes
            )
        }
    )
    result = view(changed).comparable(q.listing_id)
    assert result.level == "collection"
    assert "collection_only_fallback" in result.estimate_ask_proxy.confidence.reasons
    assert not any(
        a.target.listing_id == q.listing_id for a in view(changed).opportunities().anomalies
    )


def test_missing_rarity_not_neutral_premium(data):
    changed = data.model_copy(
        update={
            "attributes": tuple(
                a.model_copy(update={"rarity_permille": None}) for a in data.attributes
            )
        }
    )
    result = view(changed).comparable(target(data).listing_id)
    assert result.rarity_matched_ask_proxy.value is None
    assert result.rarity_matched_ask_proxy.reason == "rarity_missing"
    assert result.calibrated_rarity_premium.value is None


def test_small_comparable_sample_and_stale_target(data):
    small = view(data, policy=Policy(minimum_comparables=10)).comparable(target(data).listing_id)
    assert small.estimate_ask_proxy.value is None
    stale = view(data).comparable(target(data, number=5).listing_id)
    assert stale.estimate_ask_proxy.reason == "target_stale"
    with pytest.raises(LookupError):
        view(data).comparable("missing")


def test_opportunities_are_explicit_non_actionable_proxies(data):
    result = view(data).opportunities()
    assert len(result.anomalies) == 1
    signal = result.anomalies[0]
    assert signal.target.listing_id == target(data).listing_id
    assert signal.kind == "potential_underpriced_ask_proxy" and not signal.actionable
    assert signal.expected_profit.value is None
    assert "uncalibrated_thresholds" in result.limitations
    bounded = view(data, policy=Policy(max_anomaly_candidates=1)).opportunities()
    assert bounded.candidates_truncated and bounded.candidates_checked == 1


def test_floor_history_change_and_decimal_volatility(data):
    result = series(data)
    window = result.windows[0]
    assert window.price_change.value == 20
    assert window.relative_change.value == D(20) / 60
    assert window.observed_scan_count == 3
    assert window.volatility_proxy.value == stddev([D(10) / 60, D(10) / 70], sample=True)
    assert window.volatility_proxy.basis == "unannualized_floor_return_volatility_proxy"
    assert result.points[-1].floor.value == 80
    assert series(data, limit=2).truncated


def test_combined_observed_floor_history_is_available_without_atomic_market_index(data):
    result = history(
        data,
        "42",
        "TON",
        AT,
        AT - timedelta(seconds=600),
        Policy(),
        Filters(gift_id=target(data).gift_id),
        windows=(600,),
    )
    combined = result.series[-1]
    assert combined.source == "combined" and combined.points[-1].floor.value == 80
    assert combined.windows[0].price_change.value == 20
    assert combined.windows[0].volatility_proxy.reason == "cross_market_timeline_not_atomic"


def test_history_stale_expiry_and_missing_history(data):
    q = target(data)
    at = AT + timedelta(seconds=1000)
    result = history(data, "42", "TON", at, AT, Policy(), Filters(gift_id=q.gift_id))
    assert result.series[0].points[-1].floor.value is None
    assert any(p.origin == "stale_expiry" for p in result.series[0].points)
    assert result.series[0].windows[-1].price_change.reason == "window_outside_loaded_history"
    assert result.series[0].windows[-1].volatility_proxy.value is None
    missing = history(Dataset(), "42", "TON", AT, AT - timedelta(hours=1), Policy(), Filters())
    assert all(p.floor.value is None for s in missing.series for p in s.points)


def test_history_includes_late_availability_events(data):
    q = target(data)
    changed = data.model_copy(
        update={
            "quotes": (q.model_copy(update={"ingested_at": AT - timedelta(seconds=20)}),),
            "scans": (),
        }
    )
    result = history(changed, "42", "TON", AT, AT - timedelta(seconds=100), Policy(), Filters())
    assert result.series[0].points[0].floor.value is None
    assert any(
        p.origin == "observation" and p.at == AT - timedelta(seconds=20) and p.floor.value == 80
        for p in result.series[0].points
    )


def test_history_refuses_excess_work_instead_of_silent_sampling(data):
    large = data.model_copy(update={"quotes": data.quotes * 100000})
    with pytest.raises(AnalyticsCapacityError):
        series(large)


def test_naive_cutoff_and_invalid_prices_rejected(data):
    with pytest.raises(ValueError, match="aware_cutoff"):
        View(data, "42", "TON", datetime(2026, 1, 1))
    for price in ("-1", "NaN", "Infinity"):
        values = target(data).model_dump()
        values["price"] = price
        with pytest.raises(ValidationError):
            type(target(data)).model_validate(values)


def test_zero_ask_does_not_divide_by_zero(data):
    original = target(data)
    changed = data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update={"price": D(0)}) if q == original else q for q in data.quotes
            )
        }
    )
    spread = view(changed).comparison().spreads[0]
    assert spread.difference.value == 100
    assert spread.relative_difference.reason == "zero_baseline"


def test_results_are_deterministic_under_input_order(data):
    reversed_data = Dataset(
        quotes=tuple(reversed(data.quotes)),
        attributes=tuple(reversed(data.attributes)),
        scans=tuple(reversed(data.scans)),
    )
    assert view(data).comparison() == view(reversed_data).comparison()
    assert view(data).opportunities() == view(reversed_data).opportunities()


def test_missing_sources_penalize_combined_quality_not_source_metric(data):
    v = view(data)
    quotes = [q for q in v.fresh if q.source == "portals"]
    assert v.confidence(quotes, cross_market=True).score < v.confidence(quotes).score
    assert "missing_expected_fresh_sources" in v.confidence(quotes, cross_market=True).reasons


def test_collection_floor_spread_identifies_different_gifts(data):
    q = target(data, "tonnel", number=2)
    changed = data.model_copy(
        update={
            "quotes": tuple(
                a.model_copy(update={"price": D(90)}) if a == q else a for a in data.quotes
            )
        }
    )
    spread = view(changed).comparison().spreads[0]
    assert spread.difference.value == 10 and not spread.same_gift


def test_partial_rarity_matching_reduces_quality(data):
    q = target(data)
    changed = data.model_copy(
        update={
            "attributes": tuple(
                a.model_copy(update={"rarity_permille": None})
                if a.gift_id == q.gift_id and a.kind in ("backdrop", "symbol")
                else a
                for a in data.attributes
            )
        }
    )
    metric = view(changed).comparable(q.listing_id).rarity_matched_ask_proxy
    assert metric.value == 110
    assert (
        metric.confidence.score
        < view(data).comparable(q.listing_id).rarity_matched_ask_proxy.confidence.score
    )
    assert "rarity_fields_known_1_of_3" in metric.confidence.reasons


def test_volatility_rejects_gaps_in_observed_scan_path(data):
    q = target(data)
    points = []
    scans = []
    for seconds, price in ((-2500, 60), (-1300, 70), (-60, 80)):
        observed = AT + timedelta(seconds=seconds)
        points.append(
            q.model_copy(
                update={
                    "observed_at": observed,
                    "ingested_at": observed,
                    "price": D(price),
                    "run_id": str(seconds),
                    "identity_verified_at": observed,
                }
            )
        )
        scans.append(
            data.scans[0].model_copy(
                update={"observed_at": observed, "ingested_at": observed, "run_id": str(seconds)}
            )
        )
    changed = data.model_copy(update={"quotes": tuple(points), "scans": tuple(scans)})
    result = history(
        changed, "42", "TON", AT, AT - timedelta(seconds=2500), Policy(), Filters(), windows=(2500,)
    )
    assert result.series[0].windows[0].volatility_proxy.reason == "discontinuous_scan_history"
