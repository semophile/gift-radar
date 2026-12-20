"""Deterministic ask proxies. No sale inference, FX, fills or trading decisions."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from itertools import combinations
from statistics import median
from typing import Literal

from app.analytics.models import (
    ALL_SOURCES,
    SOURCES,
    Anomaly,
    Ask,
    AttributeValue,
    Comparable,
    ComparableResult,
    Comparison,
    Confidence,
    Currency,
    Current,
    Dataset,
    Filters,
    GroupFloor,
    Metric,
    Opportunities,
    Policy,
    QuoteFact,
    ScanFact,
    SourceSummary,
    Spread,
    available_at,
)
from app.analytics.robust import screen

D = Decimal
KINDS = ("model", "backdrop", "symbol")


def price(quote: QuoteFact) -> Decimal:
    if quote.price is None:
        raise ValueError("quote_price_unavailable")
    return quote.price


def numeric(metric: Metric) -> Decimal:
    if metric.value is None:
        raise ValueError("metric_unavailable")
    return D(metric.value)


def unknown(unit: str, reason: str, basis: str = "unavailable") -> Metric:
    return Metric(
        value=None,
        unit=unit,
        status="unavailable",
        basis=basis,
        reason=reason,
        confidence=Confidence(score=D(0), reasons=(reason,)),
    )


def measured(value, unit: str, basis: str, confidence: Confidence) -> Metric:
    return Metric(value=value, unit=unit, status="available", basis=basis, confidence=confidence)


def stddev(values: list[Decimal], sample: bool = False) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        mean = sum(values, D(0)) / len(values)
        variance = sum(((value - mean) ** 2 for value in values), D(0))
        return (variance / (len(values) - int(sample))).sqrt()


class View:
    def __init__(
        self,
        data: Dataset,
        collection_id: str,
        currency: Currency,
        at: datetime,
        policy: Policy | None = None,
        filters: Filters | None = None,
    ):
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("aware_cutoff_required")
        self.data, self.collection_id, self.currency, self.at = data, collection_id, currency, at
        self.policy, self.filters = policy or Policy(), filters or Filters()
        latest: dict[str, QuoteFact] = {}
        for quote in data.quotes:
            if (
                quote.collection_id != collection_id
                or quote.currency != currency
                or quote.source not in ALL_SOURCES
                or available_at(quote.observed_at, quote.ingested_at) > at
            ):
                continue
            old = latest.get(quote.listing_id)
            if old is None or (quote.observed_at, quote.ingested_at) > (
                old.observed_at,
                old.ingested_at,
            ):
                latest[quote.listing_id] = quote
        self.scans: dict[str, ScanFact] = {}
        for scan in data.scans:
            if scan.collection_id != collection_id or scan.source not in ALL_SOURCES:
                continue
            if scan.currency not in (currency, "NONE"):
                continue
            if available_at(scan.observed_at, scan.ingested_at) > at:
                continue
            old_scan = self.scans.get(scan.source)
            if old_scan is None or (scan.observed_at, scan.ingested_at) > (
                old_scan.observed_at,
                old_scan.ingested_at,
            ):
                self.scans[scan.source] = scan
        self.sources = (
            ALL_SOURCES
            if "getgems" in self.scans or any(q.source == "getgems" for q in latest.values())
            else SOURCES
        )
        attr_index = defaultdict(list)
        for attr in data.attributes:
            attr_index[(attr.gift_id, attr.source)].append(attr)
        self.attrs: dict[str, dict[str, AttributeValue]] = {}
        for quote in latest.values():
            facts = [
                attr
                for attr in attr_index[(quote.gift_id, quote.source)]
                if attr.observed_at <= quote.observed_at and attr.ingested_at <= at
            ]
            attrs: dict[str, AttributeValue] = {}
            for attr in sorted(facts, key=lambda item: (item.observed_at, item.ingested_at)):
                attrs[attr.kind] = AttributeValue(
                    name=attr.name, rarity_permille=attr.rarity_permille
                )
            self.attrs[quote.listing_id] = attrs
        self.quotes = [
            quote
            for quote in latest.values()
            if quote.status == "listed" and quote.price is not None and self.matches(quote)
        ]
        self.quotes.sort(key=lambda quote: (quote.source, quote.source_listing_id))
        self.fresh = [quote for quote in self.quotes if not self.stale(quote)]
        self.screen = screen([q for q in self.fresh if self.verified(q)], self.policy)
        self.outlier_ids = {o.listing_id for o in self.screen.outliers}

    def verified(self, quote: QuoteFact) -> bool:
        return quote.identity_verified and (
            quote.identity_verified_at is None or quote.identity_verified_at <= self.at
        )

    def matches(self, quote: QuoteFact) -> bool:
        if self.filters.gift_id is not None and quote.gift_id != self.filters.gift_id:
            return False
        return all(
            label is None
            or (
                kind in self.attrs[quote.listing_id]
                and self.attrs[quote.listing_id][kind].name == label
            )
            for kind, label in (
                ("model", self.filters.model),
                ("backdrop", self.filters.backdrop),
                ("symbol", self.filters.symbol),
            )
        )

    def age(self, quote: QuoteFact) -> Decimal:
        return D(str((self.at - quote.observed_at).total_seconds()))

    def stale(self, quote: QuoteFact) -> bool:
        return self.age(quote) > self.policy.stale_after_seconds

    def confidence(self, quotes: list[QuoteFact], cross_market: bool = False) -> Confidence:
        if not quotes:
            return Confidence(score=D(0), reasons=("no_fresh_observations",))
        count = len({quote.gift_id for quote in quotes})
        sample = min(D(count) / self.policy.sample_target, D(1))
        freshness = sum(
            (
                max(D(0), D(1) - self.age(quote) / (2 * self.policy.stale_after_seconds))
                for quote in quotes
            ),
            D(0),
        ) / len(quotes)
        complete = all(
            quote.source in self.scans and self.scans[quote.source].complete for quote in quotes
        )
        coverage = D(1) if complete else self.policy.partial_factor
        skew = D(
            str(
                (
                    max(q.observed_at for q in quotes) - min(q.observed_at for q in quotes)
                ).total_seconds()
            )
        )
        alignment = max(D(0), D(1) - skew / (2 * self.policy.max_source_skew_seconds))
        factors = {
            "sample": sample,
            "freshness": freshness,
            "coverage": coverage,
            "alignment": alignment,
            "cap": self.policy.confidence_cap,
        }
        score = self.policy.confidence_cap * sample * freshness * coverage * alignment
        reasons = ["uncalibrated_quality_score", "provider_feed_latency_unknown"]
        if sample < 1:
            reasons.append("small_unique_gift_sample")
        if not complete:
            reasons.append("partial_or_unknown_scan")
        if skew > self.policy.max_source_skew_seconds:
            reasons.append("noncontemporaneous_observations")
        if cross_market:
            expected = set(self.sources if self.currency == "TON" else ("telegram",))
            source_coverage = D(len({q.source for q in quotes} & expected)) / len(expected)
            score *= source_coverage
            factors["source_coverage"] = source_coverage
            if source_coverage < 1:
                reasons.append("missing_expected_fresh_sources")
        if any(not self.verified(q) for q in quotes):
            score *= self.policy.partial_factor
            factors["identity"] = self.policy.partial_factor
            reasons.append("identity_unverified_at_cutoff")
        return Confidence(score=score, factors=factors, reasons=tuple(reasons))

    def metric(
        self, quotes: list[QuoteFact], value, unit: str, basis: str, cross_market: bool = False
    ) -> Metric:
        return measured(value, unit, basis, self.confidence(quotes, cross_market))

    def floor(self, quotes: list[QuoteFact], cross_market: bool = False) -> Metric:
        if not quotes:
            return unknown(self.currency, "no_fresh_listings", "observed_subset_floor")
        return self.metric(
            quotes,
            min(price(q) for q in quotes),
            self.currency,
            "observed_subset_floor",
            cross_market,
        )

    def ask(self, quote: QuoteFact) -> Ask:
        scan = self.scans.get(quote.source)
        return Ask(
            listing_id=quote.listing_id,
            source_listing_id=quote.source_listing_id,
            gift_id=quote.gift_id,
            number=quote.number,
            source=quote.source,
            price=self.metric([quote], quote.price, self.currency, "observed_ask"),
            observed_at=quote.observed_at,
            ingested_at=quote.ingested_at,
            listed_at=quote.listed_at,
            age_seconds=self.age(quote),
            stale=self.stale(quote),
            identity_verified=self.verified(quote),
            carried_from_previous_scan=bool(scan and scan.run_id != quote.run_id),
            attributes=self.attrs[quote.listing_id],
            suspicious_outlier=quote.listing_id in self.outlier_ids,
        )

    def best(self, quotes: list[QuoteFact]) -> QuoteFact | None:
        return (
            min(quotes, key=lambda q: (price(q), q.source, q.source_listing_id)) if quotes else None
        )

    def current(self) -> Current:
        source_summaries = []
        for source in self.sources:
            observed = [q for q in self.quotes if q.source == source]
            fresh = [q for q in observed if not self.stale(q)]
            scan = self.scans.get(source)
            best = self.best(fresh)
            status: Literal["available", "stale", "missing", "no_fresh_listings"]
            status = (
                "available"
                if fresh
                else ("stale" if observed else ("no_fresh_listings" if scan else "missing"))
            )
            source_summaries.append(
                SourceSummary(
                    source=source,
                    status=status,
                    complete=scan.complete if scan else None,
                    latest_scan_at=scan.observed_at if scan else None,
                    observed_count=self.metric(
                        observed, len(observed), "listings", "observed_count"
                    ),
                    fresh_count=self.metric(fresh, len(fresh), "listings", "fresh_observed_count"),
                    stale_count=self.metric(
                        observed, len(observed) - len(fresh), "listings", "stale_count"
                    ),
                    floor=self.floor(fresh),
                    best_ask=self.ask(best) if best else None,
                )
            )
        # Combined collection comparisons require mappings known at this cutoff.
        eligible = [q for q in self.fresh if self.verified(q)]
        groups: dict[tuple[str, str], list[QuoteFact]] = defaultdict(list)
        for quote in eligible:
            groups[("gift", quote.gift_id)].append(quote)
            for kind, attr in self.attrs[quote.listing_id].items():
                groups[(kind, attr.name)].append(quote)
        gift_floors: list[GroupFloor] = []
        attribute_floors: list[GroupFloor] = []
        for (group, key), quotes in sorted(groups.items()):
            item = GroupFloor(
                group=group,
                key=key,
                floor=self.floor(quotes, cross_market=True),
                observed_count=self.metric(quotes, len(quotes), "listings", "observed_count"),
            )
            (gift_floors if group == "gift" else attribute_floors).append(item)
        prices = [price(q) for q in eligible]
        dispersion = unknown(self.currency, "insufficient_listings", "ask_dispersion_proxy")
        cv = unknown("fraction", "insufficient_listings", "ask_dispersion_proxy")
        if len(prices) >= 2:
            deviation = stddev(prices)
            dispersion = self.metric(
                eligible, deviation, self.currency, "ask_stddev_diagnostic", cross_market=True
            )
            mean = sum(prices, D(0)) / len(prices)
            if mean > 0:
                cv = self.metric(
                    eligible,
                    deviation / mean,
                    "fraction",
                    "ask_cv_diagnostic",
                    cross_market=True,
                )
        missing = {
            name: unknown(unit, reason)
            for name, unit, reason in (
                ("sales_volume", self.currency, "sales_history_unconfirmed"),
                ("sales_velocity", "sales_per_hour", "sales_history_unconfirmed"),
                ("realized_price", self.currency, "sales_history_unconfirmed"),
                ("trade_liquidity", "unknown", "sales_and_offers_unconfirmed"),
                ("fees", self.currency, "fee_contract_unknown"),
                ("fx", "unknown", "fx_unavailable"),
                ("usd_value", "USD", "fx_unavailable"),
                ("expected_profit", self.currency, "sales_and_fees_unconfirmed"),
            )
        }
        return Current(
            version=self.policy.version,
            as_of=self.at,
            collection_id=self.collection_id,
            currency=self.currency,
            filters=self.filters,
            policy=self.policy,
            floor=self.floor(eligible, cross_market=True),
            median_ask_proxy=(
                self.metric(
                    eligible,
                    median(prices),
                    self.currency,
                    "observed_ask_median_proxy",
                    cross_market=True,
                )
                if prices
                else unknown(self.currency, "no_fresh_verified_listings")
            ),
            listing_count_observed=self.metric(
                self.quotes,
                len(self.quotes),
                "listings",
                "observed_count_not_market_total",
            ),
            unique_gifts_observed=self.metric(
                eligible,
                len({q.gift_id for q in eligible}),
                "gifts",
                "fresh_verified_gift_count",
            ),
            stale_listing_count=self.metric(
                self.quotes,
                len(self.quotes) - len(self.fresh),
                "listings",
                "stale_count",
            ),
            dispersion_stddev=dispersion,
            dispersion_cv=cv,
            robust_floor_proxy=(
                self.floor(list(self.screen.inliers), cross_market=True)
                if self.screen.reliable
                else unknown(self.currency, "ambiguous_cohort")
            ),
            robust_median_ask_proxy=(
                self.metric(
                    list(self.screen.inliers),
                    median([price(q) for q in self.screen.inliers]),
                    self.currency,
                    "robust_observed_ask_median_proxy",
                    cross_market=True,
                )
                if self.screen.reliable and self.screen.inliers
                else unknown(self.currency, "no_reliable_inliers")
            ),
            ask_q25=self.metric(eligible, self.screen.q25, self.currency, "ask_quantile_diagnostic")
            if self.screen.q25 is not None
            else unknown(self.currency, "no_fresh_listings"),
            ask_q75=self.metric(eligible, self.screen.q75, self.currency, "ask_quantile_diagnostic")
            if self.screen.q75 is not None
            else unknown(self.currency, "no_fresh_listings"),
            ask_mad=self.metric(eligible, self.screen.mad, self.currency, "robust_ask_dispersion")
            if self.screen.mad is not None
            else unknown(self.currency, "no_fresh_listings"),
            ask_iqr=self.metric(eligible, self.screen.iqr, self.currency, "robust_ask_dispersion")
            if self.screen.iqr is not None
            else unknown(self.currency, "no_fresh_listings"),
            outliers=self.screen.outliers,
            sources=tuple(source_summaries),
            gift_floors=tuple(gift_floors),
            attribute_floors=tuple(attribute_floors),
            unknown=missing,
            warnings=(
                "observed_subset_not_full_market",
                "asks_not_sales",
                "stale_excluded_from_prices",
                "attribute_labels_not_document_ids",
                "fees_and_execution_unknown",
                "outliers_retained_raw_excluded_from_robust_proxies",
                "stddev_is_diagnostic_only",
            ),
        )

    def comparison(self) -> Comparison:
        spreads = []
        for left_source, right_source in combinations(self.sources, 2):
            left = self.best(
                [q for q in self.fresh if q.source == left_source and self.verified(q)]
            )
            right = self.best(
                [q for q in self.fresh if q.source == right_source and self.verified(q)]
            )
            difference = unknown(self.currency, "missing_fresh_verified_source", "ask_spread_proxy")
            relative = unknown("fraction", "missing_fresh_verified_source", "ask_spread_proxy")
            skew = None
            if left and right:
                skew = D(str(abs((left.observed_at - right.observed_at).total_seconds())))
                if skew <= self.policy.max_source_skew_seconds:
                    confidence = self.confidence([left, right])
                    difference = measured(
                        price(right) - price(left),
                        self.currency,
                        "right_ask_minus_left_ask_proxy",
                        confidence,
                    )
                    if price(left) > 0:
                        relative = measured(
                            (price(right) - price(left)) / price(left),
                            "fraction",
                            "ask_spread_proxy",
                            confidence,
                        )
                    else:
                        relative = unknown("fraction", "zero_baseline", "ask_spread_proxy")
                else:
                    difference = unknown(self.currency, "source_time_skew", "ask_spread_proxy")
                    relative = unknown("fraction", "source_time_skew", "ask_spread_proxy")
            spreads.append(
                Spread(
                    left_source=left_source,
                    right_source=right_source,
                    left_ask=self.ask(left).price
                    if left
                    else unknown(self.currency, "missing_source"),
                    right_ask=self.ask(right).price
                    if right
                    else unknown(self.currency, "missing_source"),
                    difference=difference,
                    relative_difference=relative,
                    observation_skew_seconds=skew,
                    same_gift=bool(left and right and left.gift_id == right.gift_id),
                )
            )
        return Comparison(current=self.current(), spreads=tuple(spreads))

    def comparable(
        self, listing_id: str, excluded_gift_ids: set[str] | None = None
    ) -> ComparableResult:
        target = next((q for q in self.quotes if q.listing_id == listing_id), None)
        if target is None:
            raise LookupError("listing_not_observed_at_cutoff")
        # Collapse repeated snapshots/source quotes to one best ask per other verified gift.
        pool: dict[str, QuoteFact] = {}
        for quote in self.fresh:
            if (
                quote.gift_id == target.gift_id
                or quote.gift_id in (excluded_gift_ids or set())
                or not self.verified(quote)
                or abs((quote.observed_at - target.observed_at).total_seconds())
                > self.policy.max_source_skew_seconds
            ):
                continue
            old = pool.get(quote.gift_id)
            if old is None or (price(quote), quote.source, quote.source_listing_id) < (
                price(old),
                old.source,
                old.source_listing_id,
            ):
                pool[quote.gift_id] = quote
        target_attrs = self.attrs[target.listing_id]
        levels = (
            ("model", "backdrop", "symbol"),
            ("model", "backdrop"),
            ("model", "symbol"),
            ("model",),
            (),
        )
        selected: list[QuoteFact] = []
        selected_raw_count = 0
        pool_screen = screen(list(pool.values()), self.policy)
        selected_screen = pool_screen
        level = "unavailable"
        used: tuple[str, ...] = ()
        if not self.stale(target) and self.verified(target):
            for kinds in levels:
                if any(kind not in target_attrs for kind in kinds):
                    continue
                candidates = [
                    q
                    for q in pool.values()
                    if all(
                        kind in self.attrs[q.listing_id]
                        and self.attrs[q.listing_id][kind].name == target_attrs[kind].name
                        for kind in kinds
                    )
                ]
                candidate_screen = screen(candidates, self.policy)
                if (
                    candidate_screen.reliable
                    and len(candidate_screen.inliers) >= self.policy.minimum_comparables
                ):
                    selected, used = list(candidate_screen.inliers), kinds
                    selected_screen, selected_raw_count = candidate_screen, len(candidates)
                    level = "_".join(kinds) or "collection"
                    break
        selected.sort(key=lambda q: (price(q), q.gift_id, q.source))
        unavailable_reason = (
            "target_stale"
            if self.stale(target)
            else (
                "identity_unverified_at_cutoff"
                if not self.verified(target)
                else "insufficient_unique_comparables"
            )
        )
        estimate = unknown(self.currency, unavailable_reason, "comparable_ask_proxy")
        discount = unknown("fraction", unavailable_reason, "ask_discount_proxy")
        premium = unknown("ratio", "attribute_cohort_unavailable", "attribute_premium_proxy")
        if selected:
            reference = median([price(q) for q in selected])
            confidence = self.confidence(selected)
            if selected_screen.outliers:
                confidence = confidence.model_copy(
                    update={
                        "score": confidence.score * D(len(selected)) / selected_raw_count,
                        "factors": {
                            **confidence.factors,
                            "outlier_retention": D(len(selected)) / selected_raw_count,
                        },
                        "reasons": (*confidence.reasons, "outliers_excluded_explicitly"),
                    }
                )
            if not used:
                confidence = confidence.model_copy(
                    update={
                        "score": confidence.score * self.policy.partial_factor,
                        "reasons": (*confidence.reasons, "collection_only_fallback"),
                    }
                )
            estimate = measured(reference, self.currency, "comparable_ask_proxy", confidence)
            if reference > 0:
                discount_confidence = self.confidence([target, *selected])
                discount_confidence = discount_confidence.model_copy(
                    update={
                        "score": min(confidence.score, discount_confidence.score),
                        "reasons": (*discount_confidence.reasons, "target_quality_included"),
                    }
                )
                discount = measured(
                    (reference - price(target)) / reference,
                    "fraction",
                    "ask_discount_proxy",
                    discount_confidence,
                )
            if used and pool_screen.reliable and pool_screen.inliers:
                baseline = median([price(q) for q in pool_screen.inliers])
                if baseline > 0:
                    premium = measured(
                        reference / baseline, "ratio", "attribute_premium_proxy", confidence
                    )
        known = [
            kind
            for kind in KINDS
            if kind in target_attrs and target_attrs[kind].rarity_permille is not None
        ]

        def rarity_close(quote: QuoteFact, kind: str) -> bool:
            candidate = self.attrs[quote.listing_id].get(kind)
            left = candidate.rarity_permille if candidate else None
            right = target_attrs[kind].rarity_permille
            return (
                left is not None
                and right is not None
                and abs(left - right) <= self.policy.rarity_tolerance_permille
            )

        rarity = (
            [q for q in pool.values() if known and all(rarity_close(q, kind) for kind in known)]
            if not self.stale(target) and self.verified(target)
            else []
        )
        rarity_screen = screen(rarity, self.policy)
        rarity = list(rarity_screen.inliers) if rarity_screen.reliable else []
        rarity_estimate = unknown(
            self.currency,
            "rarity_missing" if not known else "insufficient_rarity_comparables",
            "rarity_matched_ask_proxy",
        )
        if len(rarity) >= self.policy.minimum_comparables:
            quality = self.confidence(rarity)
            quality = quality.model_copy(
                update={
                    "score": quality.score * D(len(known)) / len(KINDS),
                    "reasons": (*quality.reasons, f"rarity_fields_known_{len(known)}_of_3"),
                }
            )
            rarity_estimate = self.metric(
                rarity,
                median([price(q) for q in rarity]),
                self.currency,
                "rarity_matched_ask_proxy",
            ).model_copy(update={"confidence": quality})
        inlier_stats = screen(selected, self.policy)
        return ComparableResult(
            version=self.policy.version,
            policy=self.policy,
            as_of=self.at,
            target=self.ask(target),
            level=level,
            comparables=tuple(
                Comparable(
                    gift_id=q.gift_id,
                    source=q.source,
                    source_listing_id=q.source_listing_id,
                    ask=self.ask(q).price,
                    matched_attributes=used,
                )
                for q in selected
            ),
            estimate_ask_proxy=estimate,
            discount_fraction_proxy=discount,
            attribute_premium_ratio_proxy=premium,
            rarity_matched_ask_proxy=rarity_estimate,
            rarity_comparable_count=len(rarity),
            calibrated_rarity_premium=unknown("ratio", "sales_and_calibration_unavailable"),
            outliers=selected_screen.outliers,
            comparable_count_raw=selected_raw_count,
            robust_mad=self.metric(
                selected, inlier_stats.mad, self.currency, "inlier_comparable_mad"
            )
            if selected
            else unknown(self.currency, "no_comparable_cohort"),
            robust_iqr=self.metric(
                selected, inlier_stats.iqr, self.currency, "inlier_comparable_iqr"
            )
            if selected
            else unknown(self.currency, "no_comparable_cohort"),
        )

    def opportunities(self, limit: int = 100) -> Opportunities:
        anomalies = []
        candidates = sorted(self.fresh, key=lambda q: (price(q), q.listing_id))
        for target in candidates[: self.policy.max_anomaly_candidates]:
            if not self.verified(target) or target.listing_id in self.outlier_ids:
                continue
            result = self.comparable(target.listing_id)
            discount = result.discount_fraction_proxy
            if (
                discount.value is None
                or discount.value < self.policy.anomaly_discount_fraction
                or discount.confidence.score < self.policy.anomaly_min_confidence
                # No collection-only fallback can become an attribute-adjusted opportunity.
                or result.level in ("collection", "unavailable")
            ):
                continue
            anomalies.append(
                Anomaly(
                    target=result.target,
                    reference_ask_proxy=result.estimate_ask_proxy,
                    discount_fraction_proxy=discount,
                    comparable_count=len(result.comparables),
                    comparable_level=result.level,
                    expected_profit=unknown(self.currency, "sales_and_fees_unconfirmed"),
                )
            )
        anomalies.sort(
            key=lambda item: (-numeric(item.discount_fraction_proxy), item.target.listing_id)
        )
        return Opportunities(
            as_of=self.at,
            collection_id=self.collection_id,
            currency=self.currency,
            policy=self.policy,
            anomalies=tuple(anomalies[:limit]),
            candidates_checked=min(len(candidates), self.policy.max_anomaly_candidates),
            candidates_available=len(candidates),
            candidates_truncated=len(candidates) > self.policy.max_anomaly_candidates,
            matches_available=len(anomalies),
            truncated=len(anomalies) > limit,
            limitations=(
                "ask_proxy_not_fair_value",
                "partial_market_coverage",
                "no_sale_liquidity_or_profit_estimate",
                "fees_unknown",
                "uncalibrated_thresholds",
                "no_execution_or_notification",
            ),
        )
