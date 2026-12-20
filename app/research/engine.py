"""Predeclared sweeps; only calibration chooses parameters, validation never does."""

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal

from app.analytics.models import AnalyticsCapacityError, Currency, Dataset
from app.research.diagnostics import diagnose, distribution, observed_period, ticks
from app.research.models import (
    ResearchPolicy,
    ResearchResult,
    Sufficiency,
    Trial,
    Variant,
    WalkForward,
)
from app.simulation.backtest import clipped, identifier, run_backtest
from app.simulation.models import Strategy

D = Decimal


def default_variants(baseline: Strategy) -> tuple[Variant, ...]:
    result = [Variant(name="baseline", changed_parameter="none", strategy=baseline)]
    dimensions: dict[str, tuple[Decimal | int, ...]] = {
        "minimum_opportunity_score": (D(1), D(10)),
        "discount_threshold": (D(".1"), D(".3")),
        "comparable_requirement": (2, 5),
        "minimum_agreement": (D(".5"), D(".8")),
        "freshness_ttl": (300, 1800),
        "fill_confirmation_window": (120, 300),
    }
    for dimension, values in dimensions.items():
        for value in values:
            if dimension == "minimum_opportunity_score":
                s = baseline.model_copy(update={dimension: value})
            elif dimension == "minimum_agreement":
                s = baseline.model_copy(
                    update={"signals": baseline.signals.model_copy(update={dimension: value})}
                )
            elif dimension == "fill_confirmation_window":
                s = baseline.model_copy(
                    update={
                        "observed_window_seconds": value,
                        "conservative_window_seconds": max(int(value), 120),
                    }
                )
            else:
                field = {
                    "discount_threshold": "anomaly_discount_fraction",
                    "comparable_requirement": "minimum_comparables",
                    "freshness_ttl": "stale_after_seconds",
                }[dimension]
                s = baseline.model_copy(
                    update={"analytics": baseline.analytics.model_copy(update={field: value})}
                )
            # Validate copied policy rather than letting unchecked model_copy bypass bounds.
            s = Strategy.model_validate(s.model_dump())
            if s == baseline:
                continue
            result.append(
                Variant(name=f"{dimension}:{value}", changed_parameter=dimension, strategy=s)
            )
    return tuple(result)


def trial(
    data: Dataset,
    collection_id: str,
    currency: Currency,
    start: datetime,
    end: datetime,
    variant: Variant,
) -> Trial:
    backtest = run_backtest(data, collection_id, currency, start, end, variant.strategy)
    return Trial(
        variant=variant,
        diagnostics=diagnose(data, backtest),
        signals=sum(s.kind == "potentially_underpriced" for s in backtest.signals),
        intents=sum(o.side == "buy" for o in backtest.orders),
        hypothetical_fills=sum(t.side == "buy" for t in backtest.trades),
        exits=sum(t.side == "sell" for t in backtest.trades),
        open_positions=sum(p.state == "open" for p in backtest.positions),
        paper_metrics=backtest.metrics,
        simulation_digest=backtest.dataset_digest,
    )


def sufficiency(data: Dataset, outcome: Trial, policy: ResearchPolicy) -> Sufficiency:
    rules, diag = policy.rules, outcome.diagnostics
    measurements = observed_period(data, diag.start, diag.end)
    span = D(measurements["actual_span_seconds"])
    stale, agreement = diag.stale_ratio, diag.agreement_coverage
    criteria = {
        "observed_time_span": span >= rules.minimum_window_seconds,
        "observations": measurements["observations"] >= rules.minimum_observations,
        "independent_runs": measurements["independent_runs"] >= rules.minimum_runs,
        "unique_gifts": measurements["unique_gifts"] >= rules.minimum_unique_gifts,
        "stale_ratio": stale is not None and stale <= rules.maximum_stale_ratio,
        "known_source_agreement": agreement is not None
        and agreement >= rules.minimum_agreement_coverage,
        "closed_ask_proxy_outcomes": outcome.exits >= rules.minimum_closed_outcomes,
        "candidate_scan_not_truncated": not diag.candidate_scan_truncated,
    }
    ratios = [
        min(D(1), span / rules.minimum_window_seconds),
        min(D(1), D(measurements["observations"]) / rules.minimum_observations),
        min(D(1), D(measurements["independent_runs"]) / rules.minimum_runs),
        min(D(1), D(measurements["unique_gifts"]) / rules.minimum_unique_gifts),
        max(D(0), D(1) - stale) if stale is not None else D(0),
        min(D(1), agreement / rules.minimum_agreement_coverage) if agreement is not None else D(0),
        min(D(1), D(outcome.exits) / rules.minimum_closed_outcomes),
        D(int(not diag.candidate_scan_truncated)),
    ]
    additional = max(0, rules.minimum_observations - measurements["observations"])
    seconds = max(0, rules.minimum_window_seconds - int(span))
    return Sufficiency(
        status="SUFFICIENT_FOR_PROXY_RESEARCH"
        if all(criteria.values())
        else "INSUFFICIENT_HISTORY",
        score=D(100) * sum(ratios, D(0)) / D(len(ratios)),
        criteria=criteria,
        measurements={
            **measurements,
            "stale_ratio": stale,
            "agreement_coverage": agreement,
            "closed_outcomes": outcome.exits,
        },
        additional_observations=additional,
        minimum_additional_seconds=seconds,
        suggested_days=D(seconds) / 86400,
        rules=rules,
        assumptions=(
            "predeclared_planning_targets_not_power_analysis",
            "additional_observations_do_not_guarantee_signals_or_exits",
            "window_span_not_continuous_coverage_stale_criterion_checked_separately",
            "calendar_time_cannot_guarantee_unknown_agreement_or_closed_outcomes",
        ),
    )


def run_research(
    data: Dataset,
    collection_id: str,
    currency: Currency,
    start: datetime,
    split: datetime,
    end: datetime,
    baseline: Strategy | None = None,
    policy: ResearchPolicy | None = None,
    variants: tuple[Variant, ...] | None = None,
) -> ResearchResult:
    if any(t.tzinfo is None or t.utcoffset() is None for t in (start, split, end)):
        raise ValueError("aware_research_times_required")
    if not start < split < end or end - start > timedelta(days=31):
        raise ValueError("strict_split_within_31_days_required")
    policy = policy or ResearchPolicy()
    baseline = baseline or Strategy()
    baseline = baseline.model_copy(update={"step_seconds": policy.step_seconds})
    variants = variants or default_variants(baseline)
    if len(variants) > policy.max_variants or len({v.name for v in variants}) != len(variants):
        raise AnalyticsCapacityError("research_variant_capacity_or_duplicate_name")
    if variants[0].name != "baseline" or variants[0].strategy != baseline:
        raise ValueError("first_variant_must_be_exact_baseline")
    if any(v.strategy.step_seconds != policy.step_seconds for v in variants):
        raise ValueError("research_variants_must_share_predeclared_tick_grid")
    val_start = split + timedelta(microseconds=1)
    dates = ticks(start, split, policy.step_seconds)
    val_dates = ticks(val_start, end, policy.step_seconds)
    if max(len(dates), len(val_dates)) > policy.max_ticks_per_period:
        raise AnalyticsCapacityError("research_tick_capacity_exceeded")
    data = clipped(data, collection_id, currency, end)
    work = (
        (len(dates) * len(variants) + len(val_dates) + len(ticks(start, end, policy.step_seconds)))
        * (
            len(data.quotes)
            + len(data.attributes)
            + len(data.scans)
            + min(len(data.quotes), baseline.analytics.max_anomaly_candidates) * len(data.quotes)
        )
        * 2
    )
    if work > policy.max_work:
        raise AnalyticsCapacityError("research_work_capacity_exceeded")
    digest = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    cal_data = clipped(data, collection_id, currency, split)
    trials = tuple(trial(cal_data, collection_id, currency, start, split, v) for v in variants)
    sufficient = [(t, sufficiency(cal_data, t, policy)) for t in trials]
    eligible = [
        t
        for t, s in sufficient
        if s.status == "SUFFICIENT_FOR_PROXY_RESEARCH"
        and t.paper_metrics["median_return"].value is not None
        and t.paper_metrics["max_drawdown"].value is not None
    ]
    # Selection is fully frozen before validation data is passed to the evaluator.
    chosen = (
        max(
            eligible,
            key=lambda t: (
                D(t.paper_metrics["median_return"].value or 0),
                -D(t.paper_metrics["max_drawdown"].value or 0),
                int(t.variant.name == "baseline"),
                t.variant.name,
            ),
        )
        if eligible
        else trials[0]
    )
    calibration_quality = next(s for t, s in sufficient if t.variant.name == chosen.variant.name)
    validation = trial(data, collection_id, currency, val_start, end, chosen.variant)
    validation_quality = sufficiency(data, validation, policy)
    stability = {}
    for dimension in sorted(
        {v.changed_parameter for v in variants if v.changed_parameter != "none"}
    ):
        peers = [t for t in trials if t.variant.changed_parameter == dimension]
        stability[dimension] = distribution(
            [D(t.hypothetical_fills) for t in [trials[0], *peers]],
            basis="calibration_fill_sensitivity_not_out_of_sample_stability",
        )
    enough = bool(eligible) and validation_quality.status == "SUFFICIENT_FOR_PROXY_RESEARCH"
    return ResearchResult(
        id=identifier(
            policy.version,
            digest,
            start,
            split,
            end,
            policy.model_dump(mode="json"),
            [v.model_dump(mode="json") for v in variants],
        ),
        version=policy.version,
        collection_id=collection_id,
        currency=currency,
        start=start,
        split=split,
        end=end,
        dataset_digest=digest,
        policy=policy,
        baseline_strategy=baseline,
        calibration_trials=trials,
        full_history_baseline=trial(data, collection_id, currency, start, end, variants[0]),
        walk_forward=WalkForward(
            calibration_start=start,
            calibration_end=split,
            validation_start=val_start,
            validation_end=end,
            selection_status="CALIBRATION_SELECTED" if eligible else "INSUFFICIENT_HISTORY",
            selected_variant=chosen.variant.name if eligible else None,
            evaluated_variant=chosen.variant.name,
            selection_objective="calibration_closed_ask_median_return_then_lower_drawdown_not_net_profit",
            calibration_sufficiency=calibration_quality,
            validation_sufficiency=validation_quality,
            validation=validation,
            parameter_stability=stability,
            parameter_stability_status="INSUFFICIENT_HISTORY"
            if not enough
            else "single_holdout_not_multi_fold_stability",
        ),
        history_sufficient=enough,
        status="SUFFICIENT_FOR_PROXY_RESEARCH" if enough else "INSUFFICIENT_HISTORY",
        additional_collection_days=(
            calibration_quality.minimum_additional_seconds
            + validation_quality.minimum_additional_seconds
        )
        / D(86400),
        limitations=(
            "asks_not_sales_or_bids",
            "fees_fx_execution_unknown",
            "partial_coverage",
            "listing_tick_samples_are_serially_correlated",
            "one_factor_sweep_not_full_cartesian",
            "calibration_only_selection_no_live_threshold_changes",
            "holdout_not_used_for_ranking",
            "unmarked_equity_outcomes_unavailable",
            "one_split_not_multiple_independent_walk_forward_folds",
            "closed_fill_cohort_has_selection_bias",
        ),
    )
