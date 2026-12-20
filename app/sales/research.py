"""Pure bounded shadow research; no DB/network calls or real/paper execution."""

import hashlib
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from app.sales.models import SalesDataset
from app.sales.research_models import (
    ContinuityProof,
    OutcomeFact,
    ResearchEpisode,
    SaleResearchDataset,
    SaleResearchPolicy,
    SaleResearchReport,
)


@dataclass(frozen=True)
class HorizonLabel:
    episode: ResearchEpisode
    target_at: datetime
    known_at: datetime
    positive: bool
    evidence_id: str


def known(fact: OutcomeFact | ContinuityProof) -> datetime:
    return max(fact.observed_at, fact.ingested_at)


def label_episode(
    episode: ResearchEpisode, data: SaleResearchDataset, horizon: int, cutoff: datetime
) -> tuple[HorizonLabel | None, str]:
    deadline = episode.as_of + timedelta(seconds=horizon)
    if max(episode.observed_at, episode.ingested_at) > episode.as_of:
        return None, "feature_knowledge_after_prediction_time"
    if episode.baseline_snapshot_id is not None and (
        episode.baseline_observed_at is None
        or episode.baseline_ingested_at is None
        or max(episode.baseline_observed_at, episode.baseline_ingested_at) > episode.as_of
    ):
        return None, "official_baseline_not_known_at_feature_time"
    if not episode.identity_verified:
        return None, "identity_unverified"
    if episode.stale:
        return None, "stale_features"
    if episode.baseline_snapshot_id is None:
        return None, "official_baseline_not_known_at_feature_time"
    if deadline > cutoff:
        return None, "immature_horizon"
    sales = [
        fact
        for fact in data.outcomes
        if fact.gift_id == episode.gift_id
        and fact.classification == "CONFIRMED_OFFICIAL_SALE"
        and episode.as_of < fact.event_at <= deadline
        and fact.event_at <= fact.observed_at <= fact.ingested_at
        and known(fact) <= cutoff
        and (episode.baseline_last_sale_at is None or fact.event_at > episode.baseline_last_sale_at)
    ]
    proofs = [
        fact
        for fact in data.continuity
        if fact.gift_id == episode.gift_id
        and fact.listing_id == episode.listing_id
        and fact.kind == "continuous_active_source_contract"
        and fact.contract_evidence_id
        and fact.from_at <= episode.as_of
        and fact.until_at >= deadline
        and known(fact) <= cutoff
    ]
    if sales and proofs:
        return None, "sale_and_continuity_evidence_conflict"
    if sales:
        fact = min(sales, key=lambda f: (f.event_at, known(f), f.id))
        return HorizonLabel(episode, deadline, known(fact), True, fact.id), "confirmed_positive"
    if proofs:
        proof = min(proofs, key=lambda f: (known(f), f.id))
        return HorizonLabel(episode, deadline, known(proof), False, proof.id), "proven_negative"
    return None, "ambiguous_or_discrete_followup_censored_not_negative"


def labels_for(
    data: SaleResearchDataset, collection: str, currency: str, horizon: int, cutoff: datetime
) -> tuple[tuple[HorizonLabel, ...], dict[str, int]]:
    reasons: Counter[str] = Counter()
    result = []
    used_gifts: set[str] = set()
    outcomes_by_gift: dict[str, list[OutcomeFact]] = {}
    proofs_by_gift: dict[str, list[ContinuityProof]] = {}
    for fact in data.outcomes:
        outcomes_by_gift.setdefault(fact.gift_id, []).append(fact)
    for proof in data.continuity:
        proofs_by_gift.setdefault(proof.gift_id, []).append(proof)
    for episode in sorted(data.episodes, key=lambda item: (item.as_of, item.id)):
        if (
            episode.collection_id != collection
            or episode.currency != currency
            or episode.as_of > cutoff
        ):
            continue
        if episode.gift_id in used_gifts:
            reasons["repeated_gift_excluded_from_independent_sample"] += 1
            continue
        scoped = data.model_copy(
            update={
                "outcomes": tuple(outcomes_by_gift.get(episode.gift_id, ())),
                "continuity": tuple(proofs_by_gift.get(episode.gift_id, ())),
            }
        )
        label, reason = label_episode(episode, scoped, horizon, cutoff)
        reasons[reason] += 1
        if label is not None:
            used_gifts.add(episode.gift_id)
            result.append(label)
    return tuple(result), dict(reasons)


def chronological_folds(labels: tuple[HorizonLabel, ...], start: datetime, cutoff: datetime):
    span = cutoff - start
    calibration_start, validation_start = start + span / 2, start + span * 0.75
    boundaries = (start, calibration_start, validation_start, cutoff)
    folds = []
    for lower, upper in zip(boundaries, boundaries[1:], strict=False):
        folds.append(
            tuple(
                label
                for label in labels
                if lower <= label.episode.as_of < upper
                and label.target_at < upper
                and label.known_at < upper
            )
        )
    return tuple(folds), boundaries


def metrics(labels: list[bool], probabilities: list[float], threshold: float = 0.7) -> dict:
    if not labels or len(labels) != len(probabilities):
        raise ValueError("nonempty_matching_evaluation_arrays_required")
    if any(not math.isfinite(p) or not 0 <= p <= 1 for p in probabilities):
        raise ValueError("invalid_probability")
    n = len(labels)
    rate = sum(labels) / n
    brier = sum((p - int(y)) ** 2 for p, y in zip(probabilities, labels, strict=True)) / n
    eps = 1e-12
    log_loss = (
        -sum(
            int(y) * math.log(max(eps, p)) + (1 - int(y)) * math.log(max(eps, 1 - p))
            for p, y in zip(probabilities, labels, strict=True)
        )
        / n
    )
    bins: list[dict[str, Any]] = []
    for index in range(10):
        ids = [i for i, p in enumerate(probabilities) if min(9, int(p * 10)) == index]
        bins.append(
            {
                "bin": index,
                "count": len(ids),
                "mean_prediction": sum(probabilities[i] for i in ids) / len(ids) if ids else None,
                "observed_sale_rate": sum(labels[i] for i in ids) / len(ids) if ids else None,
            }
        )
    ece = (
        sum(
            bin_["count"] * abs(bin_["mean_prediction"] - bin_["observed_sale_rate"])
            for bin_ in bins
            if bin_["count"]
        )
        / n
    )
    selected = [i for i, p in enumerate(probabilities) if p >= threshold]
    true_positive = sum(labels[i] for i in selected)
    precision = true_positive / len(selected) if selected else None
    # Equal predictions stay together: arbitrary tie ordering must not invent decile lift.
    deciles = []
    frequency = Counter(probabilities)
    decile_for = {}
    cumulative = 0
    for p, count in sorted(frequency.items()):
        decile_for[p] = min(9, int((cumulative + count / 2) * 10 / n))
        cumulative += count
    for index in range(10):
        ids = [i for i, p in enumerate(probabilities) if decile_for[p] == index]
        sale_rate = sum(labels[i] for i in ids) / len(ids) if ids else None
        deciles.append(
            {
                "decile": index,
                "count": len(ids),
                "sale_rate": sale_rate,
                "lift_vs_sample_baseline": sale_rate / rate
                if sale_rate is not None and rate > 0
                else None,
            }
        )
    return {
        "count": n,
        "confirmed_sale_rate_in_labeled_sample": rate,
        "brier": brier,
        "log_loss": log_loss,
        "reliability_bins": bins,
        "expected_calibration_error": ece,
        "high_confidence_count": len(selected),
        "precision": precision,
        "recall": true_positive / sum(labels) if sum(labels) else None,
        "lift_vs_baseline": precision / rate if precision is not None and rate else None,
        "sale_rate_by_prediction_decile": deciles,
        "population_basis": "verified_labeled_sample_not_complete_market",
    }


def isotonic_fit(probabilities: list[float], labels: list[bool]) -> tuple[tuple[float, float], ...]:
    if len(probabilities) != len(labels) or not labels:
        raise ValueError("matching_calibration_arrays_required")
    blocks: list[list[float]] = []
    grouped: dict[float, list[bool]] = {}
    for p, y in zip(probabilities, labels, strict=True):
        if not math.isfinite(p) or not 0 <= p <= 1:
            raise ValueError("invalid_probability")
        grouped.setdefault(p, []).append(y)
    for p, values in sorted(grouped.items()):
        blocks.append([p, float(sum(values)), float(len(values))])
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            right, left = blocks.pop(), blocks.pop()
            blocks.append([right[0], right[1] + left[1], right[2] + left[2]])
    return tuple((p, successes / n) for p, successes, n in blocks)


def isotonic_predict(
    curve: tuple[tuple[float, float], ...], probabilities: list[float]
) -> list[float]:
    if not curve:
        raise ValueError("calibration_curve_missing")
    return [
        next((value for edge, value in curve if p <= edge), curve[-1][1]) for p in probabilities
    ]


def kaplan_meier(records: list[tuple[float, bool]]) -> dict:
    if any(not math.isfinite(duration) or duration < 0 for duration, _ in records):
        raise ValueError("invalid_survival_duration")
    survival = 1.0
    curve = []
    for duration in sorted({d for d, event in records if event}):
        at_risk = sum(d >= duration for d, _ in records)
        events = sum(d == duration and event for d, event in records)
        survival *= 1 - events / at_risk
        curve.append(
            {
                "seconds": duration,
                "at_risk": at_risk,
                "events": events,
                "survival_estimate": survival,
            }
        )
    return {
        "curve": curve,
        "records": len(records),
        "events": sum(e for _, e in records),
        "right_censored": sum(not e for _, e in records),
        "maximum_followup_seconds": max((d for d, _ in records), default=0),
        "quantiles_seconds": {
            name: next(
                (point["seconds"] for point in curve if 1 - point["survival_estimate"] >= fraction),
                None,
            )
            for name, fraction in (("P25", 0.25), ("P50", 0.5), ("P75", 0.75))
        },
        "calibrated": False,
        "status": "EXPERIMENTAL" if curve else "INSUFFICIENT_HISTORY",
    }


def survival_records(data: SaleResearchDataset, episodes, cutoff: datetime):
    records = []
    excluded: Counter[str] = Counter()
    outcomes_by_gift: dict[str, list[OutcomeFact]] = {}
    proofs_by_gift: dict[str, list[ContinuityProof]] = {}
    for fact in data.outcomes:
        outcomes_by_gift.setdefault(fact.gift_id, []).append(fact)
    for proof in data.continuity:
        proofs_by_gift.setdefault(proof.gift_id, []).append(proof)
    for episode in episodes:
        if not episode.identity_verified or episode.stale or episode.baseline_snapshot_id is None:
            excluded["features_identity_freshness_or_baseline_unavailable"] += 1
            continue
        sales = [
            fact
            for fact in outcomes_by_gift.get(episode.gift_id, ())
            if fact.gift_id == episode.gift_id
            and episode.as_of < fact.event_at <= cutoff
            and known(fact) <= cutoff
            and fact.classification == "CONFIRMED_OFFICIAL_SALE"
        ]
        first = min(sales, key=lambda fact: fact.event_at) if sales else None
        if first is not None and first.first_event_in_episode_proven:
            records.append(((first.event_at - episode.as_of).total_seconds(), True))
            continue
        proofs = [
            proof
            for proof in proofs_by_gift.get(episode.gift_id, ())
            if proof.gift_id == episode.gift_id
            and proof.listing_id == episode.listing_id
            and proof.kind == "continuous_active_source_contract"
            and proof.from_at <= episode.as_of
            and known(proof) <= cutoff
            and proof.until_at <= cutoff
        ]
        if proofs and first is None:
            duration = (max(proof.until_at for proof in proofs) - episode.as_of).total_seconds()
            records.append((duration, False))
        else:
            excluded[
                "interval_censored_first_sale_unproven"
                if first
                else "no_continuous_at_risk_exposure_proof"
            ] += 1
    return records, dict(excluded)


def fold_quality(folds, policy: SaleResearchPolicy) -> dict:
    requirements = (
        policy.minimum_train_rows,
        policy.minimum_calibration_rows,
        policy.minimum_validation_rows,
    )
    durations = (
        policy.minimum_train_seconds,
        policy.minimum_calibration_seconds,
        policy.minimum_validation_seconds,
    )
    result = {}
    for name, fold, minimum, duration in zip(
        ("train", "calibration", "validation"), folds, requirements, durations, strict=True
    ):
        positive = sum(row.positive for row in fold)
        ticks = sorted({row.episode.as_of for row in fold})
        span = (ticks[-1] - ticks[0]).total_seconds() if ticks else 0
        result[name] = {
            "rows": len(fold),
            "positive": positive,
            "negative": len(fold) - positive,
            "independent_gifts": len({row.episode.gift_id for row in fold}),
            "feature_span_seconds": span,
            "sufficient": len(fold) >= minimum
            and min(positive, len(fold) - positive) >= policy.minimum_class_count
            and span >= duration,
        }
    return result


def feature_matrix(rows):
    return [
        [
            *row.episode.categories,
            *(
                value if value is not None else float("nan")
                for value in row.episode.numeric_features
            ),
        ]
        for row in rows
    ]


def train_classifier(training, policy: SaleResearchPolicy):
    # Existing pinned dependency; only imported after all sample/time/class gates pass.
    from catboost import CatBoostClassifier

    model = CatBoostClassifier(
        iterations=policy.iterations,
        depth=policy.depth,
        loss_function="Logloss",
        random_seed=42,
        thread_count=1,
        task_type="CPU",
        verbose=False,
        allow_writing_files=False,
        bootstrap_type="No",
        use_best_model=False,
        has_time=True,
    )
    model.fit(
        feature_matrix(training), [int(row.positive) for row in training], cat_features=[0, 1, 2, 3]
    )
    return model


def fit_classifier(training, calibration, validation, policy: SaleResearchPolicy):
    model = train_classifier(training, policy)
    return (
        [float(row[1]) for row in model.predict_proba(feature_matrix(calibration))],
        [float(row[1]) for row in model.predict_proba(feature_matrix(validation))],
    )


def calibrated_values(curve, probabilities, sample_size: int):
    # A finite calibration sample cannot establish literal certainty at 0 or 1.
    return [
        (p * sample_size + 0.5) / (sample_size + 1) for p in isotonic_predict(curve, probabilities)
    ]


def candidate_comparison(
    folds, data: SaleResearchDataset, boundaries, horizon, policy: SaleResearchPolicy
) -> list[dict]:
    train, calibration, validation = folds
    ys_cal, ys_val = ([row.positive for row in rows] for rows in (calibration, validation))
    baseline = sum(row.positive for row in train) / len(train)
    raw_cal, raw_val = fit_classifier(train, calibration, validation, policy)
    records, _ = survival_records(data, [row.episode for row in train], boundaries[1])
    km = kaplan_meier(records)
    supported = (
        km["maximum_followup_seconds"] >= horizon and km["events"] >= policy.minimum_class_count
    )
    survival_probability = 1 - next(
        (
            point["survival_estimate"]
            for point in reversed(km["curve"])
            if point["seconds"] <= horizon
        ),
        1,
    )
    candidates = [
        ("A_horizon_classifier", raw_cal, raw_val),
        ("C_transparent_prevalence", [baseline] * len(calibration), [baseline] * len(validation)),
    ]
    if supported:
        candidates.append(
            (
                "B_kaplan_meier",
                [survival_probability] * len(calibration),
                [survival_probability] * len(validation),
            )
        )
    result = []
    for name, cal, val in candidates:
        curve = isotonic_fit(cal, ys_cal)
        adjusted = calibrated_values(curve, val, len(calibration))
        result.append(
            {
                "candidate": name,
                "calibration_method": "isotonic_calibration_only_finite_sample_smoothing",
                "calibration_metrics": metrics(
                    ys_cal,
                    calibrated_values(curve, cal, len(calibration)),
                    policy.high_confidence_threshold,
                ),
                "validation_metrics": metrics(ys_val, adjusted, policy.high_confidence_threshold),
                "raw_scores_publicly_exposed": False,
            }
        )
    if not supported:
        result.append(
            {
                "candidate": "B_kaplan_meier",
                "status": "UNAVAILABLE",
                "reason": "continuous_exposure_or_first_event_or_horizon_support_missing",
            }
        )
    return result


def run_research(
    data: SaleResearchDataset,
    collection_id: str,
    currency: str,
    as_of: datetime,
    policy: SaleResearchPolicy | None = None,
    *,
    train_models: bool = True,
) -> SaleResearchReport:
    policy = policy or SaleResearchPolicy()
    if as_of.tzinfo is None:
        raise ValueError("aware_asof_required")
    if len(data.episodes) + len(data.outcomes) + len(data.continuity) > policy.max_rows:
        raise ValueError("sale_research_capacity_exceeded")
    episodes = sorted(
        (
            row
            for row in data.episodes
            if row.collection_id == collection_id
            and row.currency == currency
            and row.as_of <= as_of
        ),
        key=lambda row: (row.as_of, row.id),
    )
    eligible_data = data.model_copy(
        update={
            "episodes": tuple(episodes),
            "outcomes": tuple(fact for fact in data.outcomes if known(fact) <= as_of),
            "continuity": tuple(proof for proof in data.continuity if known(proof) <= as_of),
        }
    )
    digest = hashlib.sha256(eligible_data.model_dump_json().encode()).hexdigest()
    unique = list({episode.gift_id: episode for episode in reversed(episodes)}.values())
    records, excluded = survival_records(eligible_data, unique, as_of)
    survival = {
        **kaplan_meier(records),
        "excluded": excluded,
        "first_sale_event_times_not_inferred_from_sparse_last_sale_feed": True,
    }
    reports = []
    for horizon in policy.horizons:
        labels, rejects = labels_for(eligible_data, collection_id, currency, horizon, as_of)
        start = episodes[0].as_of if episodes else as_of
        folds, boundaries = chronological_folds(labels, start, as_of)
        quality = fold_quality(folds, policy)
        entry: dict[str, Any] = {
            "horizon_seconds": horizon,
            "status": "INSUFFICIENT_HISTORY",
            "probability": None,
            "calibrated": False,
            "positive_labels": sum(row.positive for row in labels),
            "negative_labels": sum(not row.positive for row in labels),
            "rejections": rejects,
            "folds": quality,
            "boundaries": [value.isoformat() for value in boundaries],
            "horizon_intervals_and_label_knowledge_purged_at_every_boundary": True,
            "candidate_comparison": [],
            "selected_candidate": None,
        }
        if not all(fold["sufficient"] for fold in quality.values()):
            reports.append(entry)
            continue
        if not train_models:
            entry.update(
                status="EXPERIMENTAL",
                reason="eligible_but_read_endpoint_never_trains",
                probability=None,
                calibrated=False,
            )
            reports.append(entry)
            continue
        comparison = candidate_comparison(folds, eligible_data, boundaries, horizon, policy)
        baseline = next(row for row in comparison if row["candidate"] == "C_transparent_prevalence")
        available = [row for row in comparison if "calibration_metrics" in row]
        # Selection is frozen on calibration; validation is a gate, never a tuning objective.
        chosen = min(
            available,
            key=lambda row: (
                row["calibration_metrics"]["brier"],
                row["calibration_metrics"]["log_loss"],
                row["candidate"],
            ),
        )
        val, base = chosen["validation_metrics"], baseline["validation_metrics"]
        bins_supported = all(
            bin_["count"] >= policy.minimum_bin_count
            for bin_ in val["reliability_bins"]
            if bin_["count"]
        )
        passed = val["brier"] < base["brier"] * (1 - policy.minimum_brier_improvement)
        passed &= val["log_loss"] < base["log_loss"]
        passed &= val["expected_calibration_error"] <= policy.maximum_calibration_error
        passed &= bins_supported
        entry.update(
            status="SHADOW_VALIDATED" if passed else "EXPERIMENTAL",
            calibrated=passed,
            selected_candidate=chosen["candidate"],
            candidate_comparison=comparison,
            probability_reason="no_specific_current_listing_forecast_was_requested",
            validation_gates_passed=passed,
        )
        reports.append(entry)
    status: Literal["INSUFFICIENT_HISTORY", "EXPERIMENTAL", "SHADOW_VALIDATED"] = (
        "SHADOW_VALIDATED"
        if any(row["status"] == "SHADOW_VALIDATED" for row in reports)
        else "INSUFFICIENT_HISTORY"
    )
    if status != "SHADOW_VALIDATED":
        status = (
            "EXPERIMENTAL"
            if any(row["status"] == "EXPERIMENTAL" for row in reports)
            else "INSUFFICIENT_HISTORY"
        )
    return SaleResearchReport(
        collection_id=collection_id,
        currency=currency,
        as_of=as_of,
        status=status,
        dataset_digest=digest,
        horizons=tuple(reports),
        survival=survival,
        calibrated=status == "SHADOW_VALIDATED",
    )


def from_sales_data(data: SalesDataset, at: datetime) -> SaleResearchDataset:
    """Freeze first eligible listing state after an official baseline became known.

    No quote, complete scan, owner change or historical claim creates continuity proof.
    """
    if at.tzinfo is None:
        raise ValueError("aware_asof_required")
    by_gift: dict[str, list] = {}
    by_provider_id = {}
    for value in data.values:
        if max(value.observed_at, value.ingested_at) <= at:
            by_gift.setdefault(value.gift_id, []).append(value)
            by_provider_id[value.id] = value
    for values in by_gift.values():
        values.sort(
            key=lambda value: (value.observed_at, value.ingested_at, value.id), reverse=True
        )
    attributes: dict[tuple[str, str, str], list] = {}
    for fact in data.analytics.attributes:
        if max(fact.observed_at, fact.ingested_at) <= at:
            attributes.setdefault((fact.gift_id, fact.source, fact.kind), []).append(fact)
    for facts in attributes.values():
        facts.sort(key=lambda fact: (fact.observed_at, fact.ingested_at), reverse=True)
    episodes = []
    first_known: dict[str, datetime] = {}
    used: set[str] = set()
    quotes = sorted(
        data.analytics.quotes,
        key=lambda quote: (
            max(quote.observed_at, quote.ingested_at),
            quote.listing_id,
        ),
    )
    for quote in quotes:
        feature_at = max(quote.observed_at, quote.ingested_at)
        if quote.identity_verified_at:
            feature_at = max(feature_at, quote.identity_verified_at)
        if feature_at > at or quote.status != "listed":
            continue
        first_known.setdefault(quote.listing_id, feature_at)
        if quote.listing_id in used:
            continue
        baseline = next(
            (
                value
                for value in by_gift.get(quote.gift_id, ())
                if max(value.observed_at, value.ingested_at) <= feature_at
                and (
                    value.reported_sale_event_at is None
                    or value.reported_sale_event_at <= value.observed_at
                )
            ),
            None,
        )
        if baseline is None:
            continue
        names = []
        for kind in ("model", "backdrop", "symbol"):
            selected_attr = next(
                (
                    fact
                    for fact in attributes.get((quote.gift_id, quote.source, kind), ())
                    if fact.observed_at <= quote.observed_at and fact.ingested_at <= feature_at
                ),
                None,
            )
            names.append(selected_attr.name if selected_attr else "unknown")
        scans = [
            scan
            for scan in data.analytics.scans
            if scan.source == quote.source
            and scan.collection_id == quote.collection_id
            and scan.currency in (quote.currency, "NONE")
            and max(scan.observed_at, scan.ingested_at) <= feature_at
        ]
        last_scan = (
            max(scans, key=lambda scan: (scan.observed_at, scan.ingested_at)) if scans else None
        )
        partial = last_scan is None or not last_scan.complete
        stale = (feature_at - quote.observed_at).total_seconds() > 900
        price_feature = math.log(float(quote.price)) if quote.price and quote.price > 0 else None
        episodes.append(
            ResearchEpisode(
                id=quote.snapshot_id or quote.listing_id + ":" + feature_at.isoformat(),
                gift_id=quote.gift_id,
                listing_id=quote.listing_id,
                collection_id=quote.collection_id,
                currency=quote.currency,
                source=quote.source,
                as_of=feature_at,
                observed_at=quote.observed_at,
                ingested_at=quote.ingested_at,
                identity_verified=quote.identity_verified,
                baseline_snapshot_id=baseline.id,
                baseline_observed_at=baseline.observed_at,
                baseline_ingested_at=baseline.ingested_at,
                baseline_last_sale_at=baseline.reported_sale_event_at,
                categories=(quote.source, *names),
                numeric_features=(
                    price_feature,
                    (feature_at - first_known[quote.listing_id]).total_seconds(),
                    float(quote.number),
                    float(partial),
                    float(stale),
                    None,
                    None,
                    None,
                ),
                partial=partial,
                stale=stale,
            )
        )
        used.add(quote.listing_id)
    outcomes = []
    for sale in data.sales:
        if max(sale.observed_at, sale.ingested_at) > at:
            continue
        baseline_id = sale.provenance.get("baseline_snapshot_id")
        baseline = by_provider_id.get(baseline_id) if isinstance(baseline_id, str) else None
        if baseline is None:
            baseline = next(
                (
                    value
                    for value in by_gift.get(sale.gift_id, ())
                    if value.observed_at < sale.event_at
                    and max(value.observed_at, value.ingested_at) <= sale.observed_at
                    and (
                        value.reported_sale_event_at is None
                        or value.reported_sale_event_at < sale.event_at
                    )
                ),
                None,
            )
        if baseline is None or baseline.observed_at >= sale.event_at:
            continue
        outcomes.append(
            OutcomeFact(
                id=sale.id,
                gift_id=sale.gift_id,
                event_at=sale.event_at,
                observed_at=sale.observed_at,
                ingested_at=sale.ingested_at,
                classification="CONFIRMED_OFFICIAL_SALE",
                baseline_observed_at=baseline.observed_at,
                prior_last_sale_at=baseline.reported_sale_event_at,
                first_event_in_episode_proven=False,
            )
        )
    return SaleResearchDataset(episodes=tuple(episodes), outcomes=tuple(outcomes), continuity=())


def model_status(
    data: SaleResearchDataset,
    collection_id: str,
    currency: str,
    as_of: datetime,
    policy: SaleResearchPolicy | None = None,
) -> dict:
    result = run_research(
        data, collection_id, currency, as_of, policy, train_models=False
    ).model_dump(mode="json")
    result["training_triggered"] = False
    result["persisted_validation_artifact"] = None
    return result


def sale_probability(
    data: SaleResearchDataset,
    episode: ResearchEpisode,
    horizon: int,
    as_of: datetime,
    policy: SaleResearchPolicy | None = None,
) -> dict:
    """Explicit shadow forecast. Never emits a percentage before validation/support gates."""
    base = {
        "gift_id": episode.gift_id,
        "listing_id": episode.listing_id,
        "collection_id": episode.collection_id,
        "currency": episode.currency,
        "as_of": as_of.isoformat(),
        "horizon_seconds": horizon,
        "probability": None,
        "calibrated": False,
        "shadow_only": True,
        "trading_enabled": False,
    }
    if episode.as_of != as_of or not episode.identity_verified or episode.stale:
        return {**base, "status": "UNAVAILABLE", "reason": "fresh_verified_asof_features_required"}
    policy = policy or SaleResearchPolicy()
    if horizon not in policy.horizons:
        raise ValueError("requested_horizon_not_in_research_policy")
    policy = policy.model_copy(update={"horizons": (horizon,)})
    report = run_research(data, episode.collection_id, episode.currency, as_of, policy)
    result = report.horizons[0]
    if result["status"] != "SHADOW_VALIDATED":
        return {
            **base,
            "status": result["status"],
            "reason": "confirmed_labels_calibration_and_chronological_validation_required",
        }
    if result["selected_candidate"] != "A_horizon_classifier":
        return {**base, "status": "UNAVAILABLE", "reason": "conditional_model_not_validated"}
    labels, _ = labels_for(data, episode.collection_id, episode.currency, horizon, as_of)
    dates = [
        row.as_of
        for row in data.episodes
        if row.collection_id == episode.collection_id
        and row.currency == episode.currency
        and row.as_of <= as_of
    ]
    folds, _ = chronological_folds(labels, min(dates), as_of)
    train, calibration, _ = folds
    support = [row for row in calibration if row.episode.categories == episode.categories]
    if len(support) < policy.minimum_bin_count:
        return {
            **base,
            "status": "LOW_CONFIDENCE",
            "reason": "attribute_source_cohort_support_missing",
        }
    positive_support = sum(row.positive for row in support)
    if min(positive_support, len(support) - positive_support) < policy.minimum_class_count:
        return {
            **base,
            "status": "LOW_CONFIDENCE",
            "reason": "attribute_cohort_class_support_missing",
        }
    for index, value in enumerate(episode.numeric_features):
        if value is None:
            continue
        observed = [
            row.episode.numeric_features[index]
            for row in support
            if row.episode.numeric_features[index] is not None
        ]
        if not observed or not min(observed) <= value <= max(observed):
            return {
                **base,
                "status": "LOW_CONFIDENCE",
                "reason": "feature_outside_calibration_support",
            }
    classifier = train_classifier(train, policy)
    raw_cal = [float(row[1]) for row in classifier.predict_proba(feature_matrix(calibration))]
    feature_only = HorizonLabel(
        episode, as_of + timedelta(seconds=horizon), as_of, False, "features"
    )
    raw = float(classifier.predict_proba(feature_matrix((feature_only,)))[0][1])
    curve = isotonic_fit(raw_cal, [row.positive for row in calibration])
    probability = calibrated_values(curve, [raw], len(calibration))[0]
    return {
        **base,
        "status": "SHADOW_VALIDATED",
        "probability": probability,
        "calibrated": True,
        "calibration_support": len(support),
        "model_dataset_digest": report.dataset_digest,
        "basis": "conditional_verified_label_shadow_forecast_not_guaranteed_exit_or_profit",
        "validation_gates_passed": True,
        "fees_fx_and_native_execution_unknown": True,
    }


def opportunity_v2(
    *,
    underpricing=None,
    liquidity=None,
    sale_probability=None,
    time_to_exit=None,
    data_quality=None,
    source_agreement=None,
    model_confidence=None,
    costs=None,
) -> dict:
    return {
        "status": "SHADOW_RESEARCH_ONLY",
        "score": None,
        "expected_profit": None,
        "components": {
            "underpricing": underpricing,
            "liquidity": liquidity,
            "sale_probability": sale_probability,
            "time_to_exit": time_to_exit,
            "data_quality": data_quality,
            "source_agreement": source_agreement,
            "model_confidence": model_confidence,
            "costs": costs,
        },
        "formula_status": "not_validated_no_hand_written_profit_formula",
        "existing_phase4_score_replaced": False,
        "trading_enabled": False,
    }
