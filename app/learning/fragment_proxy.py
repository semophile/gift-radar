"""Fragment-only observed ask proxy research; never canonical identities or sale labels."""

import hashlib
import math
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median

from catboost import CatBoostRegressor

from app.learning.models import LearningPolicy

TARGET = "future_same_fragment_source_subject_ask_proxy"
SCOPE = "fragment:TON:ask-proxy"


@dataclass(frozen=True)
class Quote:
    subject: str
    price: Decimal
    observed_at: datetime
    ingested_at: datetime
    partial: bool = True

    @property
    def known_at(self):
        return max(self.observed_at, self.ingested_at)


@dataclass(frozen=True)
class Pair:
    quote: Quote
    future: Quote
    features: tuple[float, ...]

    @property
    def label(self):
        return math.log(float(self.future.price)) - math.log(float(self.quote.price))


def parse(rows, at: datetime, maximum: int = 100000) -> tuple[tuple[Quote, ...], dict]:
    quotes: dict[tuple[str, datetime], Quote] = {}
    conflicts: set[tuple[str, datetime]] = set()
    rejected: Counter = Counter()
    for row in rows:
        if row.source != "fragment" or row.kind != "fragment_research_observation":
            continue
        if max(row.observed_at, row.ingested_at) > at:
            rejected["future_knowledge"] += 1
            continue
        for raw in row.details.get("source_quote_proxies", ()):
            try:
                subject = raw["source_subject"]
                price = Decimal(raw["reported_ask_proxy"])
                observed = datetime.fromisoformat(raw["observed_at"])
                if (
                    not re.fullmatch(r"/gift/[a-zA-Z][a-zA-Z0-9]*-[1-9][0-9]{0,12}", subject)
                    or raw["currency"] != "TON"
                    or raw["status"] != "For sale"
                    or not price.is_finite()
                    or price <= 0
                    or not math.isfinite(float(price))
                    or float(price) == 0
                    or observed.tzinfo is None
                    or observed > row.observed_at
                    or row.observed_at > row.ingested_at
                    or observed > row.ingested_at
                ):
                    raise ValueError("invalid_quote")
                key = (subject, observed)
                if key in conflicts:
                    rejected["conflicting_quote"] += 1
                    continue
                prior = quotes.get(key)
                if prior and prior.price != price:
                    conflicts.add(key)
                    del quotes[key]
                    rejected["conflicting_quote"] += 1
                    continue
                if prior is None or row.ingested_at < prior.ingested_at:
                    quotes[key] = Quote(subject, price, observed, row.ingested_at)
                if len(quotes) > maximum:
                    raise OverflowError("fragment_quote_capacity")
            except (KeyError, TypeError, ValueError, InvalidOperation):
                rejected["invalid_quote"] += 1
    return tuple(sorted(quotes.values(), key=lambda q: (q.known_at, q.subject))), dict(rejected)


def pairs(quotes: tuple[Quote, ...], horizon: int, stale: int = 7200):
    by_subject: dict[str, list[Quote]] = defaultdict(list)
    for quote in quotes:
        by_subject[quote.subject].append(quote)
    result = []
    rejects: Counter = Counter()
    for history in by_subject.values():
        history.sort(key=lambda q: q.observed_at)
        observed_times = [q.observed_at for q in history]
        for i, quote in enumerate(history):
            if (quote.known_at - quote.observed_at).total_seconds() > stale:
                rejects["stale_feature"] += 1
                continue
            deadline = quote.known_at + timedelta(seconds=horizon)
            future_index = bisect_left(observed_times, deadline)
            future = history[future_index] if future_index < len(history) else None
            if future is None:
                rejects["missing_future_observation_not_sale"] += 1
                continue
            if (future.known_at - deadline).total_seconds() > stale:
                rejects["stale_target"] += 1
                continue
            previous = history[i - 1] if i else None
            momentum = (
                math.log(float(quote.price)) - math.log(float(previous.price))
                if previous and previous.known_at <= quote.known_at
                else 0.0
            )
            result.append(Pair(quote, future, (math.log(float(quote.price)), momentum)))
    return tuple(result), dict(rejects)


def audit(rows, at: datetime, policy: LearningPolicy | None = None) -> dict:
    policy = policy or LearningPolicy()
    quotes, rejected = parse(rows, at, policy.max_rows)
    horizons = []
    for horizon in policy.horizons:
        examples, failures = pairs(quotes, horizon)
        ticks = sorted({int(p.quote.known_at.timestamp()) // policy.step_seconds for p in examples})
        entry = {
            "horizon_seconds": horizon,
            "status": "INSUFFICIENT_HISTORY",
            "paired_rows": len(examples),
            "independent_ticks": len(ticks),
            "rejections": failures,
            "training_triggered": False,
        }
        if len(ticks) >= 4:
            b1, b2 = (
                ticks[len(ticks) // 2] * policy.step_seconds,
                ticks[3 * len(ticks) // 4] * policy.step_seconds,
            )
            train = tuple(p for p in examples if p.future.known_at.timestamp() < b1)
            calibration = tuple(
                p
                for p in examples
                if b1 <= p.quote.known_at.timestamp() < b2 and p.future.known_at.timestamp() < b2
            )
            validation = tuple(p for p in examples if p.quote.known_at.timestamp() >= b2)
            folds = (train, calibration, validation)
            minimum = (
                (
                    policy.minimum_train_rows,
                    policy.minimum_train_ticks,
                    policy.minimum_train_seconds,
                ),
                (
                    policy.minimum_validation_rows,
                    policy.minimum_validation_ticks,
                    policy.minimum_validation_seconds,
                ),
                (
                    policy.minimum_validation_rows,
                    policy.minimum_validation_ticks,
                    policy.minimum_validation_seconds,
                ),
            )
            quality = []
            for fold, (n, t, span) in zip(folds, minimum, strict=True):
                times = sorted(
                    {int(p.quote.known_at.timestamp()) // policy.step_seconds for p in fold}
                )
                quality.append(
                    {
                        "rows": len(fold),
                        "independent_ticks": len(times),
                        "sufficient": len(fold) >= n
                        and len(times) >= t
                        and len(times) > 1
                        and (times[-1] - times[0]) * policy.step_seconds >= span,
                    }
                )
            entry["folds"] = quality
            if all(q["sufficient"] for q in quality):
                model = CatBoostRegressor(
                    iterations=min(policy.iterations, 200),
                    depth=policy.depth,
                    loss_function="RMSE",
                    random_seed=42,
                    thread_count=1,
                    verbose=False,
                    allow_writing_files=False,
                    bootstrap_type="No",
                    allow_const_label=True,
                )
                model.fit([p.features for p in train], [p.label for p in train])
                cal_predictions = model.predict([p.features for p in calibration], thread_count=1)
                offset = median(
                    p.label - float(v) for p, v in zip(calibration, cal_predictions, strict=True)
                )
                residuals = sorted(
                    p.label - float(v) for p, v in zip(calibration, cal_predictions, strict=True)
                )
                low, high = residuals[len(residuals) // 10], residuals[9 * len(residuals) // 10]
                predictions = model.predict([p.features for p in validation], thread_count=1)
                errors = [
                    abs(p.label - float(v) - offset)
                    for p, v in zip(validation, predictions, strict=True)
                ]
                baseline = [abs(p.label) for p in validation]
                mae, baseline_mae = sum(errors) / len(errors), sum(baseline) / len(baseline)
                coverage = sum(
                    float(v) + low <= p.label <= float(v) + high
                    for p, v in zip(validation, predictions, strict=True)
                ) / len(validation)

                def pinball(residual, alpha):
                    return max(alpha * residual, (alpha - 1) * residual)

                candidate_pinball = sum(
                    pinball(p.label - float(v) - adjustment, alpha)
                    for p, v in zip(validation, predictions, strict=True)
                    for alpha, adjustment in ((0.1, low), (0.5, offset), (0.9, high))
                ) / (3 * len(validation))
                baseline_pinball = sum(
                    pinball(p.label, alpha) for p in validation for alpha in (0.1, 0.5, 0.9)
                ) / (3 * len(validation))
                entry.update(
                    status="SHADOW_VALIDATED"
                    if mae < baseline_mae * (1 - policy.minimum_improvement)
                    and coverage >= policy.minimum_interval_coverage
                    and candidate_pinball < baseline_pinball
                    else "REJECTED",
                    training_triggered=True,
                    validation_mae_log=mae,
                    persistence_baseline_mae_log=baseline_mae,
                    calibration_offset_log=offset,
                    interval_coverage=coverage,
                    validation_pinball=candidate_pinball,
                    persistence_baseline_pinball=baseline_pinball,
                    model_deployed=False,
                )
        horizons.append(entry)
    latest = max((q.observed_at for q in quotes), default=None)
    return {
        "status": "SHADOW_VALIDATED"
        if any(e["status"] == "SHADOW_VALIDATED" for e in horizons)
        else "EXPERIMENTAL"
        if any(e["training_triggered"] for e in horizons)
        else "INSUFFICIENT_HISTORY",
        "target": TARGET,
        "as_of": at.isoformat(),
        "currency": "TON",
        "source": "fragment",
        "quote_count": len(quotes),
        "unique_source_subjects": len({q.subject for q in quotes}),
        "horizons": horizons,
        "parse_rejections": rejected,
        "identity_verified": False,
        "canonical_ingestion": False,
        "partial": True,
        "sale_probability": None,
        "predictions": [],
        "marketplace_calls": 0,
        "trading_enabled": False,
        "source_age_seconds": (at - latest).total_seconds() if latest else None,
        "stale": latest is None or (at - latest).total_seconds() > 7200,
        "dataset_digest": hashlib.sha256(repr(quotes).encode()).hexdigest(),
        "limitations": [
            "asks_not_sales_or_profit",
            "source_identity_only_not_verified_canonical_gift",
            "selection_and_partial_coverage_bias",
            "conditional_on_future_quote_availability",
            "no_deployed_forecast_or_execution",
        ],
    }
