"""Deterministic hypothetical asks; no real market trades or execution assumptions hidden."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest
from pydantic import ValidationError

from app.analytics.engine import View
from app.analytics.models import AnalyticsCapacityError, Dataset, Policy
from app.analytics.robust import quantile, screen
from app.simulation.backtest import run_backtest
from app.simulation.fills import fill_order
from app.simulation.models import BacktestResult, Order, Position, SignalPolicy, Strategy
from app.simulation.signals import generate, identity_conflicts
from tests.test_analytics import AT

D = Decimal


@pytest.fixture
def paper_data():
    return Dataset.model_validate_json(Path("tests/fixtures/paper-observations.json").read_text())


def quote(data, source="portals", number=1, seconds=0):
    return next(
        q
        for q in data.quotes
        if q.source == source
        and q.number == number
        and q.observed_at == AT + timedelta(seconds=seconds)
    )


def simulate(data, mode="observed-only", seconds=600, **kwargs):
    return run_backtest(
        data,
        "42",
        "TON",
        AT,
        AT + timedelta(seconds=seconds),
        Strategy(fill_mode=mode, step_seconds=60, **kwargs),
    )


def buy(data, **updates):
    q = quote(data)
    result = Order(
        id="test-order",
        signal_id="test-signal",
        listing_id=q.listing_id,
        source_listing_id=q.source_listing_id,
        gift_id=q.gift_id,
        number=q.number,
        source=q.source,
        side="buy",
        created_at=AT,
        expires_at=AT + timedelta(seconds=1200),
        limit_ask=D(80),
        reason="test-intent",
        fill_mode="observed-only",
    )
    return result.model_copy(update=updates)


def change(data, predicate, **updates):
    return data.model_copy(
        update={
            "quotes": tuple(
                q.model_copy(update=updates) if predicate(q) else q for q in data.quotes
            )
        }
    )


def extreme(data):
    original = quote(data, number=4)
    q = original.model_copy(
        update={
            "price": D(100000),
            "number": 10,
            "gift_id": str(uuid5(NAMESPACE_URL, "synthetic-extreme-gift")),
            "listing_id": str(uuid5(NAMESPACE_URL, "synthetic-extreme-listing")),
            "source_listing_id": "synthetic-extreme-ask",
        }
    )
    attrs = tuple(
        a.model_copy(update={"gift_id": q.gift_id})
        for a in data.attributes
        if a.gift_id == original.gift_id
    )
    return data.model_copy(
        update={"quotes": (*data.quotes, q), "attributes": (*data.attributes, *attrs)}
    )


def test_100000_ask_retained_and_robust_reference_unchanged(paper_data):
    changed = extreme(paper_data)
    before = changed.model_dump_json()
    v = View(changed, "42", "TON", AT)
    target = quote(paper_data)
    comp = v.comparable(target.listing_id)
    assert comp.estimate_ask_proxy.value == 110
    assert len(comp.outliers) == 1 and comp.outliers[0].observed_price == 100000
    assert comp.comparable_count_raw == 4 and len(comp.comparables) == 3
    assert comp.robust_mad.value == comp.robust_iqr.value == 10
    current = v.current()
    assert current.robust_median_ask_proxy.value == 105
    assert current.dispersion_stddev.value > 10000
    assert current.dispersion_stddev.basis == "ask_stddev_diagnostic"
    assert current.outliers and current.listing_count_observed.value == 8
    signals = generate(v)
    outlier = next(s for s in signals.items if s.kind == "suspicious_outlier")
    assert outlier.observed_price.value == 100000 and outlier.reference_price.value == 110
    assert outlier.opportunity_score is None and outlier.evidence[0].suspicious_outlier
    assert changed.model_dump_json() == before


def test_zero_mad_and_iqr_use_relative_fence(paper_data):
    fresh = list(View(paper_data, "42", "TON", AT).fresh)
    unique = {q.gift_id: q for q in fresh}
    quotes = [q.model_copy(update={"price": D(100)}) for q in unique.values()]
    q = quotes[-1].model_copy(
        update={"gift_id": "extreme", "listing_id": "extreme", "price": D(100000)}
    )
    result = screen([*quotes, q], Policy())
    assert result.mad == result.iqr == 0 and len(result.outliers) == 1
    assert result.reliable and len(result.inliers) == 4
    assert quantile(list(map(D, (100, 110, 120))), D("0.25")) == 105


def test_majority_extremes_make_cohort_unavailable(paper_data):
    changed = change(paper_data, lambda q: q.number >= 3, price=D(100000))
    comp = View(changed, "42", "TON", AT).comparable(quote(changed).listing_id)
    assert comp.estimate_ask_proxy.value is None
    assert not any(
        s.kind == "potentially_underpriced" for s in generate(View(changed, "42", "TON", AT)).items
    )


def test_outlier_same_gift_other_market_is_not_spread(paper_data):
    data = change(paper_data, lambda q: q.number == 1 and q.source == "telegram", price=D(100000))
    batch = generate(View(data, "42", "TON", AT))
    assert any(s.kind == "suspicious_outlier" and s.source == "telegram" for s in batch.items)
    assert not any(
        s.kind == "cross_market_spread" and any(e.source == "telegram" for e in s.evidence)
        for s in batch.items
    )


def test_signal_fields_and_score_are_quality_rank(paper_data):
    batch = generate(View(paper_data, "42", "TON", AT))
    s = next(s for s in batch.items if s.kind == "potentially_underpriced")
    assert s.timestamp == AT and s.observed_price.value == 80 and s.reference_price.value == 110
    assert s.discount_fraction.value == D(30) / 110
    rank = s.opportunity_score
    assert rank and 0 < rank.value <= 100 and not rank.calibrated_probability
    assert "not_profit_probability" in rank.basis
    assert rank.factors["partial_scan"] == D("0.5")
    assert all(0 <= f <= 1 for f in rank.factors.values())
    assert s.reasons and s.evidence and not s.freshness.stale
    assert all(
        e.observed_at <= AT
        and e.ingested_at <= AT
        and e.identity_verified
        and e.snapshot_id is not None
        for e in s.evidence
    )


def test_complete_flag_changes_quality_not_market_count(paper_data):
    completed = paper_data.model_copy(
        update={"scans": tuple(s.model_copy(update={"complete": True}) for s in paper_data.scans)}
    )
    a = next(
        s
        for s in generate(View(paper_data, "42", "TON", AT)).items
        if s.kind == "potentially_underpriced"
    )
    b = next(
        s
        for s in generate(View(completed, "42", "TON", AT)).items
        if s.kind == "potentially_underpriced"
    )
    assert b.opportunity_score.value == a.opportunity_score.value * 2
    assert View(paper_data, "42", "TON", AT).current().market_complete is False


@pytest.mark.parametrize(
    "condition", ["number_conflict", "two_ids_same_number", "attributes", "unverified"]
)
def test_identity_conflict_never_scored_or_filled(paper_data, condition):
    target = quote(paper_data)
    if condition == "number_conflict":
        data = change(paper_data, lambda q: q.number == 1 and q.source == "tonnel", number=20)
    elif condition == "two_ids_same_number":
        data = change(paper_data, lambda q: q.number == 2, number=1)
    elif condition == "attributes":
        data = paper_data.model_copy(
            update={
                "attributes": tuple(
                    a.model_copy(update={"name": "Conflict"})
                    if a.gift_id == target.gift_id and a.source == "tonnel" and a.kind == "model"
                    else a
                    for a in paper_data.attributes
                )
            }
        )
    else:
        data = change(paper_data, lambda q: q.number == 1, identity_verified=False)
    v = View(data, "42", "TON", AT + timedelta(seconds=60))
    signals = [s for s in generate(v).items if s.gift_id == target.gift_id]
    assert any(s.kind == "identity_mismatch" for s in signals)
    assert not any(s.opportunity_score and s.opportunity_score.value is not None for s in signals)
    assert fill_order(v, buy(data), Strategy())[0] is None
    if condition != "unverified":
        assert target.gift_id in identity_conflicts(v)


def test_same_gift_spreads_and_skew(paper_data):
    signals = [
        s
        for s in generate(View(paper_data, "42", "TON", AT)).items
        if s.kind == "cross_market_spread"
    ]
    assert len(signals) == 3
    assert sorted(s.spread_amount.value for s in signals) == [20, 20, 40]
    assert all(len({e.gift_id for e in s.evidence}) == 1 for s in signals)
    data = change(
        paper_data,
        lambda q: q.source == "tonnel" and q.observed_at == AT,
        observed_at=AT - timedelta(seconds=500),
        ingested_at=AT - timedelta(seconds=500),
    )
    assert not any(
        s.kind == "cross_market_spread" and any(e.source == "tonnel" for e in s.evidence)
        for s in generate(View(data, "42", "TON", AT)).items
    )


def test_stale_and_missing_sources_are_explicit(paper_data):
    v = View(paper_data, "42", "TON", AT + timedelta(seconds=1501))
    assert sum(s.kind == "stale_source_warning" for s in generate(v).items) == 3
    assert not any(s.kind == "potentially_underpriced" for s in generate(v).items)
    data = paper_data.model_copy(
        update={
            "quotes": tuple(q for q in paper_data.quotes if q.source != "tonnel"),
            "scans": tuple(s for s in paper_data.scans if s.source != "tonnel"),
        }
    )
    assert any(
        s.kind == "insufficient_data" and s.source == "tonnel"
        for s in generate(View(data, "42", "TON", AT)).items
    )


def test_asof_signal_unchanged_by_future_price_attributes_and_late_ingestion(paper_data):
    q = quote(paper_data)
    future = q.model_copy(
        update={
            "price": D(1),
            "observed_at": AT + timedelta(seconds=1),
            "ingested_at": AT + timedelta(seconds=1),
        }
    )
    late = q.model_copy(update={"price": D(2), "ingested_at": AT + timedelta(seconds=1)})
    attr = paper_data.attributes[0].model_copy(
        update={"name": "Future", "ingested_at": AT + timedelta(seconds=1)}
    )
    changed = paper_data.model_copy(
        update={
            "quotes": (*paper_data.quotes, future, late),
            "attributes": (*paper_data.attributes, attr),
        }
    )
    assert generate(View(changed, "42", "TON", AT)) == generate(View(paper_data, "42", "TON", AT))
    unverified = change(
        paper_data, lambda q: q.number == 1, identity_verified=False, identity_verified_at=None
    )
    future_proof = change(
        paper_data,
        lambda q: q.number == 1,
        identity_verified=True,
        identity_verified_at=AT + timedelta(days=1),
    )
    assert generate(View(unverified, "42", "TON", AT)) == generate(
        View(future_proof, "42", "TON", AT)
    )


@pytest.mark.parametrize(
    "mode,entry,exit_price",
    [("optimistic", 60, "110"), ("observed-only", 60, "110"), ("conservative", 120, "108.90")],
)
def test_paper_modes_and_gross_pnl(paper_data, mode, entry, exit_price):
    result = simulate(paper_data, mode)
    assert [t.side for t in result.trades] == ["buy", "sell"]
    assert result.trades[0].timestamp == AT + timedelta(seconds=entry)
    assert result.trades[1].price == D(exit_price)
    assert result.trades[1].timestamp > result.trades[0].timestamp
    assert result.positions[0].state == "closed" and result.positions[0].real_net_profit is None
    assert result.metrics["simulated_entries"].value == result.metrics["simulated_exits"].value == 1
    assert result.metrics["win_count"].value == 1 and result.metrics["loss_count"].value == 0
    assert (
        result.metrics["median_return"].value > 0
        and result.metrics["median_time_in_position"].value > 0
    )
    assert result.metrics["signal_precision_proxy"].basis.endswith("proxy")
    assert all(
        t.hypothetical_fees is None and not t.fill.actual_execution_confirmed for t in result.trades
    )


@pytest.mark.parametrize(
    "mode,filled", [("optimistic", True), ("observed-only", False), ("conservative", False)]
)
def test_no_refresh_does_not_prove_observed_fill(paper_data, mode, filled):
    only_initial = paper_data.model_copy(
        update={"quotes": tuple(q for q in paper_data.quotes if q.observed_at == AT)}
    )
    result = simulate(only_initial, mode, seconds=180)
    assert bool(result.trades) == filled
    if filled:
        assert (
            "optimistic_availability_and_execution_assumption" in result.trades[0].fill.assumptions
        )
    else:
        assert all(o.state == "pending" for o in result.orders)


def test_conservative_partial_confirmations_not_erased_by_later_complete(paper_data):
    data = paper_data.model_copy(
        update={
            "quotes": tuple(
                q for q in paper_data.quotes if q.observed_at != AT + timedelta(seconds=60)
            ),
            "scans": tuple(
                s.model_copy(update={"complete": True})
                if s.observed_at == AT + timedelta(seconds=120)
                else s
                for s in paper_data.scans
            ),
        }
    )
    v = View(data, "42", "TON", AT + timedelta(seconds=120))
    assert fill_order(v, buy(data), Strategy(fill_mode="conservative"))[0] is None
    full = data.model_copy(
        update={"scans": tuple(s.model_copy(update={"complete": True}) for s in data.scans)}
    )
    assert fill_order(View(full, "42", "TON", v.at), buy(full), Strategy(fill_mode="conservative"))[
        0
    ]


@pytest.mark.parametrize(
    "case",
    [
        "same_run",
        "tombstone",
        "late_ingestion",
        "price_limit",
        "expired",
        "same_tick",
        "already_filled",
    ],
)
def test_fill_rejections(paper_data, case):
    data, order, at = paper_data, buy(paper_data), AT + timedelta(seconds=60)
    if case == "same_run":
        data = change(data, lambda q: q.source == "portals", run_id=quote(data).run_id)
    elif case == "tombstone":
        q = quote(data).model_copy(
            update={
                "status": "missing_unconfirmed",
                "price": None,
                "observed_at": AT + timedelta(seconds=30),
                "ingested_at": AT + timedelta(seconds=30),
            }
        )
        data = data.model_copy(update={"quotes": (*data.quotes, q)})
    elif case == "late_ingestion":
        data = change(data, lambda q: q.observed_at > AT, ingested_at=AT + timedelta(days=1))
    elif case == "price_limit":
        order = buy(data, limit_ask=D(1))
    elif case == "expired":
        order = buy(data, expires_at=AT + timedelta(seconds=59))
    elif case == "same_tick":
        at = AT
    else:
        order = buy(data, state="filled")
    assert fill_order(View(data, "42", "TON", at), order, Strategy())[0] is None


def test_sell_requires_future_observation_even_optimistic(paper_data):
    q = quote(paper_data)
    p = Position(
        id="p",
        order_id="o",
        signal_id="s",
        gift_id=q.gift_id,
        number=q.number,
        listing_id=q.listing_id,
        source=q.source,
        currency="TON",
        opened_at=AT,
        entry_price=D(80),
    )
    order = buy(paper_data, side="sell", position_id="p")
    data = paper_data.model_copy(
        update={"quotes": tuple(q for q in paper_data.quotes if q.observed_at == AT)}
    )
    fill, reason = fill_order(
        View(data, "42", "TON", AT + timedelta(seconds=60)),
        order,
        Strategy(fill_mode="optimistic"),
        p,
    )
    assert fill is None and reason == "exit_requires_new_observation_after_entry"


def test_hypothetical_fees_separate_from_gross_and_real_unknown(paper_data):
    a = simulate(paper_data)
    b = simulate(paper_data, hypothetical_fee_bps=D(10), hypothetical_flat_fee=D("0.1"))
    assert a.metrics["gross_pnl"].value == b.metrics["gross_pnl"].value == 30
    assert a.metrics["hypothetical_net_pnl"].value is None
    assert b.metrics["hypothetical_net_pnl"].value == D("29.61")
    assert b.positions[0].hypothetical_fees == D("0.39")
    assert b.metrics["real_net_profit"].value is None and b.positions[0].real_net_profit is None


def test_future_append_prefix_backtest_and_input_order_deterministic(paper_data):
    initial = paper_data.model_dump_json()
    result = simulate(paper_data)
    reversed_data = paper_data.model_copy(
        update={
            "quotes": tuple(reversed(paper_data.quotes)),
            "attributes": tuple(reversed(paper_data.attributes)),
            "scans": tuple(reversed(paper_data.scans)),
        }
    )
    assert simulate(reversed_data) == result
    q = quote(paper_data).model_copy(
        update={
            "price": D(100000),
            "observed_at": AT + timedelta(days=1),
            "ingested_at": AT + timedelta(days=1),
        }
    )
    assert simulate(paper_data.model_copy(update={"quotes": (*paper_data.quotes, q)})) == result
    prefix = simulate(paper_data, seconds=120)
    assert prefix.signals == tuple(s for s in result.signals if s.timestamp <= prefix.end)
    assert prefix.trades == tuple(t for t in result.trades if t.timestamp <= prefix.end)
    assert paper_data.model_dump_json() == initial


def test_outlier_exit_not_filled_and_missing_marks_unknown(paper_data):
    data = change(
        paper_data,
        lambda q: (
            q.source == "portals" and q.number == 1 and q.observed_at >= AT + timedelta(seconds=240)
        ),
        price=D(100000),
    )
    result = simulate(data)
    assert len(result.trades) == 1 and result.positions[0].state == "open"
    assert (
        result.metrics["gross_pnl"].value is None and result.metrics["max_drawdown"].value is None
    )
    assert result.metrics["signal_precision_proxy"].value is None
    assert result.positions[0].mark_ask_proxy is None


def test_hold_no_forced_liquidation_and_budget(paper_data):
    result = simulate(paper_data, seconds=120)
    assert result.positions[0].state == "open" and len(result.trades) == 1
    assert simulate(paper_data, initial_cash=D(79)).trades == ()
    assert simulate(paper_data, max_entry_notional=D(79)).trades == ()


def test_backtest_loss_drawdown_and_unconfirmed_holding_mark(paper_data):
    losses = change(
        paper_data,
        lambda q: (
            q.source == "portals" and q.number == 1 and q.observed_at >= AT + timedelta(seconds=240)
        ),
        price=D(60),
    )
    result = simulate(losses)
    assert result.metrics["gross_pnl"].value == -20
    assert result.metrics["win_count"].value == 0 and result.metrics["loss_count"].value == 1
    assert result.metrics["max_drawdown"].value == D("0.02")
    assert result.metrics["median_return"].value == D("-0.25")
    stale = paper_data.model_copy(
        update={
            "quotes": tuple(
                q for q in paper_data.quotes if q.observed_at <= AT + timedelta(seconds=180)
            )
        }
    )
    held = simulate(stale, seconds=2100)
    assert held.positions[0].state == "open" and held.metrics["gross_pnl"].value is None
    assert held.metrics["max_drawdown"].value is None


def test_result_json_roundtrip_and_bounded_provenance(paper_data):
    result = simulate(paper_data)
    assert BacktestResult.model_validate_json(result.model_dump_json()) == result
    batch = generate(View(paper_data, "42", "TON", AT), SignalPolicy(max_reference_evidence=1))
    s = next(s for s in batch.items if s.kind == "potentially_underpriced")
    assert len(s.evidence) == 2 and s.evidence_available == 4 and s.evidence_truncated
    assert s.reference_price.value == 110


def test_capacity_and_timestamp_guards(paper_data):
    with pytest.raises(AnalyticsCapacityError, match="tick"):
        simulate(paper_data, max_ticks=2)
    with pytest.raises(AnalyticsCapacityError, match="signal"):
        simulate(paper_data, max_signals=1)
    with pytest.raises(ValueError, match="aware"):
        run_backtest(paper_data, "42", "TON", AT.replace(tzinfo=None), AT)
    with pytest.raises(ValueError, match="31_days"):
        run_backtest(paper_data, "42", "TON", AT, AT + timedelta(days=32))
    with pytest.raises(ValidationError):
        Strategy(minimum_fill_latency_seconds=0)
