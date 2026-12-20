from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import combinations
from statistics import median

from app.analytics.engine import View, price
from app.analytics.models import Dataset, QuoteFact, available_at
from app.analytics.robust import quantile
from app.research.models import Diagnostics, Distribution
from app.simulation.models import BacktestResult
from app.simulation.signals import identity_conflicts, score

D = Decimal


def distribution(values: list[Decimal], missing: int = 0, basis: str | None = None) -> Distribution:
    center = median(values) if values else None
    q25, q75 = (quantile(values, D(".25")), quantile(values, D(".75"))) if values else (None, None)
    return Distribution(
        count=len(values),
        missing=missing,
        minimum=min(values) if values else None,
        maximum=max(values) if values else None,
        median=center,
        p10=quantile(values, D(".1")) if values else None,
        p25=q25,
        p75=q75,
        p90=quantile(values, D(".9")) if values else None,
        mad=median([abs(v - center) for v in values]) if center is not None else None,
        iqr=q75 - q25 if q75 is not None and q25 is not None else None,
        **({"basis": basis} if basis else {}),
    )


def ticks(start: datetime, end: datetime, seconds: int) -> list[datetime]:
    result = [
        start + timedelta(seconds=i * seconds)
        for i in range(int((end - start).total_seconds()) // seconds + 1)
    ]
    if result[-1] != end:
        result.append(end)
    return result


def diagnose(data: Dataset, result: BacktestResult) -> Diagnostics:
    strategy, start, end = result.strategy, result.start, result.end
    dates = ticks(start, end, strategy.step_seconds)
    funnel: Counter[str] = Counter()
    rejects: Counter[str] = Counter()
    unknown: Counter[str] = Counter()
    samples: dict[str, list[Decimal]] = defaultdict(list)
    missing: Counter[str] = Counter()
    truncated = False
    examples: list[dict] = []
    all_latest = stale_count = fresh_count = outlier_count = agreement_candidates = agreements = 0
    for at in dates:
        view = View(data, result.collection_id, result.currency, at, strategy.analytics)
        conflicts = identity_conflicts(view)
        all_latest += len(view.quotes)
        stale_count += sum(view.stale(q) for q in view.quotes)
        fresh_count += len(view.fresh)
        outlier_count += len(view.outlier_ids)
        candidates = sorted(view.quotes, key=lambda q: (view.stale(q), price(q), q.listing_id))
        truncated |= len(candidates) > strategy.analytics.max_anomaly_candidates
        for q in candidates[: strategy.analytics.max_anomaly_candidates]:
            samples["freshness_seconds"].append(view.age(q))
            funnel["candidates"] += 1
            if view.stale(q):
                rejects["stale"] += 1
                continue
            funnel["fresh"] += 1
            if not view.verified(q):
                rejects["identity_unverified"] += 1
                continue
            if q.gift_id in conflicts:
                rejects["identity_conflict"] += 1
                continue
            funnel["verified_identity"] += 1
            if q.listing_id in view.outlier_ids:
                rejects["suspicious_outlier"] += 1
                continue
            funnel["inlier"] += 1
            comp = view.comparable(q.listing_id, excluded_gift_ids=conflicts)
            # Describe selected and available model cohorts; never guess a valuation.
            model = view.attrs[q.listing_id].get("model")
            same_model = {
                p.gift_id
                for p in view.fresh
                if p.gift_id != q.gift_id
                and p.gift_id not in conflicts
                and view.verified(p)
                and p.listing_id not in view.outlier_ids
                and abs((p.observed_at - q.observed_at).total_seconds())
                <= strategy.analytics.max_source_skew_seconds
                and model is not None
                and view.attrs[p.listing_id].get("model") is not None
                and view.attrs[p.listing_id]["model"].name == model.name
            }
            samples["same_model_available_unique_gifts"].append(D(len(same_model)))
            samples["selected_comparable_sample_size"].append(D(len(comp.comparables)))
            if comp.estimate_ask_proxy.value is None:
                rejects["insufficient_robust_comparables"] += 1
                missing["discount_fraction"] += 1
                missing["opportunity_score"] += 1
                continue
            funnel["reliable_comparables"] += 1
            discount = D(comp.discount_fraction_proxy.value or 0)
            samples["discount_fraction"].append(discount)
            rank = score(view, q, comp, strategy.signals, conflicts)
            if rank.value is not None:
                samples["opportunity_score"].append(rank.value)
            else:
                missing["opportunity_score"] += 1
            agreement_candidates += 1
            if rank.agreement.value is not None:
                agreements += 1
                samples["source_agreement"].append(D(rank.agreement.value))
            else:
                unknown["source_agreement_unavailable"] += 1
                missing["source_agreement"] += 1
            unknown.update(r for r in rank.reasons if r.startswith("unknown_"))
            if comp.level == "collection":
                rejects["collection_only_fallback"] += 1
                continue
            funnel["attribute_cohort"] += 1
            if discount < strategy.analytics.anomaly_discount_fraction:
                rejects["discount_below_threshold"] += 1
                continue
            funnel["discount_pass"] += 1
            if (
                comp.discount_fraction_proxy.confidence.score
                < strategy.analytics.anomaly_min_confidence
            ):
                rejects["confidence_below_threshold"] += 1
                continue
            funnel["confidence_pass"] += 1
            minimum = strategy.signals.minimum_agreement
            if minimum is not None and (
                rank.agreement.value is None or D(rank.agreement.value) < minimum
            ):
                rejects["source_agreement_gate"] += 1
                continue
            funnel["underpriced_signal"] += 1
            if rank.value is None or rank.value < strategy.minimum_opportunity_score:
                rejects["opportunity_score_below_threshold"] += 1
                if len(examples) < 10:
                    examples.append(
                        {
                            "at": at.isoformat(),
                            "listing_id": q.listing_id,
                            "source_listing_id": q.source_listing_id,
                            "source": q.source,
                            "observed_price": str(q.price),
                            "discount": str(discount),
                            "score": str(rank.value),
                            "threshold": str(strategy.minimum_opportunity_score),
                            "factors": {k: str(v) for k, v in rank.factors.items()},
                            "reasons": list(rank.reasons),
                            "comparable_gifts": len(comp.comparables),
                        }
                    )
                continue
            funnel["score_pass"] += 1
        groups: dict[str, dict[str, QuoteFact]] = defaultdict(dict)
        for q in view.fresh:
            if not view.verified(q) or q.gift_id in conflicts or q.listing_id in view.outlier_ids:
                continue
            old = groups[q.gift_id].get(q.source)
            if old is None or price(q) < price(old):
                groups[q.gift_id][q.source] = q
        for peers in groups.values():
            for a, b in combinations(view.sources, 2):
                left, right = peers.get(a), peers.get(b)
                if left and right and price(left) > 0:
                    if (
                        abs((left.observed_at - right.observed_at).total_seconds())
                        <= strategy.analytics.max_source_skew_seconds
                    ):
                        samples["signed_same_gift_spread_amount"].append(price(right) - price(left))
                        samples["signed_same_gift_spread_fraction"].append(
                            (price(right) - price(left)) / price(left)
                        )
    intents = sum(o.side == "buy" for o in result.orders)
    funnel["intents"] = intents
    funnel["hypothetical_fills"] = sum(t.side == "buy" for t in result.trades)
    funnel["exits"] = sum(t.side == "sell" for t in result.trades)
    # Above-threshold listing ticks can repeat; counts are not unique executable opportunities.
    rejects.update(
        {
            k: v
            for k, v in result.entry_rejections.items()
            if k != "opportunity_score_below_threshold"
        }
    )
    fills = result.fill_attempt_rejections
    names = (
        "freshness_seconds",
        "discount_fraction",
        "opportunity_score",
        "selected_comparable_sample_size",
        "same_model_available_unique_gifts",
        "source_agreement",
        "signed_same_gift_spread_amount",
        "signed_same_gift_spread_fraction",
    )
    return Diagnostics(
        start=start,
        end=end,
        ticks=len(dates),
        candidates_checked=funnel["candidates"],
        candidate_scan_truncated=truncated or result.candidate_scans_truncated,
        funnel=dict(funnel),
        first_rejections=dict(rejects),
        unknown_counts=dict(unknown),
        signal_counts=dict(Counter(s.kind for s in result.signals)),
        fill_rejections=dict(fills),
        distributions={name: distribution(samples[name], missing[name]) for name in names},
        stale_ratio=D(stale_count) / all_latest if all_latest else None,
        outlier_frequency=D(outlier_count) / fresh_count if fresh_count else None,
        agreement_coverage=D(agreements) / agreement_candidates if agreement_candidates else None,
        score_rejection_examples=tuple(examples),
    )


def observed_period(data: Dataset, start: datetime, end: datetime) -> dict:
    facts = [q for q in data.quotes if start <= available_at(q.observed_at, q.ingested_at) <= end]
    instants = sorted({available_at(q.observed_at, q.ingested_at) for q in facts})
    return {
        "observations": len(facts),
        "unique_gifts": len({q.gift_id for q in facts}),
        "independent_runs": len({q.run_id for q in facts}),
        "actual_span_seconds": D(str((instants[-1] - instants[0]).total_seconds()))
        if instants
        else D(0),
    }
