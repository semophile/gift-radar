"""Observed-coverage research; never full market volume or an invented exit probability."""

from collections import Counter
from datetime import datetime
from decimal import Decimal
from statistics import median

from app.analytics.models import QuoteFact
from app.analytics.robust import quantile, screen
from app.sales.lifecycle import execution_price, reconstruct
from app.sales.models import (
    Lifecycle,
    OfficialSaleFact,
    ProviderFact,
    SalePolicy,
    SalesDataset,
    known,
)

HORIZONS = (3600, 21600, 86400, 259200, 604800)
D = Decimal


def visible_sales(data: SalesDataset, at: datetime) -> tuple[OfficialSaleFact, ...]:
    return tuple(
        {
            s.id: s
            for s in data.sales
            if known(s.observed_at, s.ingested_at, at) and s.event_at <= at
        }.values()
    )


def liquidity(data: SalesDataset, at: datetime, policy: SalePolicy | None = None) -> dict:
    policy = policy or SalePolicy()
    lives = reconstruct(data, at, policy)
    sales = visible_sales(data, at)
    gifts = {life.gift_id for life in lives}
    durations: dict[str, Decimal] = {}
    executions = set()
    for sale in sales:
        matching = [
            life
            for life in lives
            if life.gift_id == sale.gift_id and life.first_known_at <= sale.event_at
        ]
        if matching:
            first = min(life.first_seen_at for life in matching)
            durations[sale.id] = D(str((sale.event_at - first).total_seconds()))
        if execution_price(sale, list(data.analytics.quotes), at, policy) is not None:
            executions.add(sale.id)
    times = list(durations.values())
    rates = []
    by_gift: dict[str, Lifecycle] = {}
    for life in lives:
        if (
            life.gift_id not in by_gift
            or life.first_known_at < by_gift[life.gift_id].first_known_at
        ):
            by_gift[life.gift_id] = life
    for horizon in HORIZONS:
        mature = {
            gid: life
            for gid, life in by_gift.items()
            if (at - life.first_known_at).total_seconds() >= horizon
        }
        confirmed = {
            s.gift_id
            for s in sales
            if s.gift_id in mature
            and mature[s.gift_id].first_known_at < s.event_at
            and (s.event_at - mature[s.gift_id].first_known_at).total_seconds() <= horizon
        }
        rates.append(
            {
                "horizon_seconds": horizon,
                "mature_observed_gifts": len(mature),
                "confirmed_gifts": len(confirmed),
                "right_censored_gifts": len(by_gift) - len(mature),
                "observed_confirmed_sale_fraction_lower_bound": (
                    D(len(confirmed)) / len(mature)
                    if len(mature) >= policy.minimum_sample
                    else None
                ),
                "status": "LOW_CONFIDENCE"
                if len(mature) >= policy.minimum_sample
                else "INSUFFICIENT_HISTORY",
                "basis": "confirmed_events_in_mature_observed_gift_cohort_not_sale_probability",
                "limitations": [
                    "ambiguous_and_unobserved_sales_remain_unknown",
                    "first_observation_is_left_truncated_listing_start",
                    "repeated_asks_do_not_prove_continuous_availability",
                ],
            }
        )
    ages = [life.observed_age_seconds for life in lives]
    quotes: dict[str, QuoteFact] = {}
    for q in data.analytics.quotes:
        if (
            known(q.observed_at, q.ingested_at, at)
            and q.identity_verified
            and (q.identity_verified_at is not None and q.identity_verified_at <= at)
            and (q.listing_id not in quotes or q.observed_at > quotes[q.listing_id].observed_at)
        ):
            quotes[q.listing_id] = q
    ask_groups: dict[str, list] = {}
    for q in quotes.values():
        if (
            q.status == "listed"
            and q.price is not None
            and (at - q.observed_at).total_seconds() <= policy.stale_after_seconds
        ):
            ask_groups.setdefault(q.currency, []).append(q)
    from app.analytics.models import Policy

    asks = {currency: screen(items, Policy()).median for currency, items in ask_groups.items()}
    # Provider anchors carry their own observation age; polling never refreshes event recency.
    latest_values: dict[str, ProviderFact] = {}
    for value in data.values:
        if known(value.observed_at, value.ingested_at, at) and (
            value.gift_id not in latest_values
            or value.observed_at > latest_values[value.gift_id].observed_at
        ):
            latest_values[value.gift_id] = value
    anchors = [
        {
            "gift_id": v.gift_id,
            "currency": v.currency,
            "unit": "provider_fiat_minor_units",
            "floor_price_minor": v.estimates.get("floor_price_minor"),
            "average_sale_price_minor": v.estimates.get("average_price_minor"),
            "last_sale_event_at": v.reported_sale_event_at,
            "last_sale_price_minor": v.reported_sale_price_minor,
            "last_sale_event_age_seconds": (at - v.reported_sale_event_at).total_seconds()
            if v.reported_sale_event_at
            else None,
            "data_age_seconds": (at - v.observed_at).total_seconds(),
            "stale": (at - v.observed_at).total_seconds() > policy.official_stale_after_seconds,
            "ask_to_last_sale_gap": None,
            "ask_to_official_average_gap": None,
            "gap_reason": "provider_fiat_not_native_ask_no_verified_fx",
        }
        for v in latest_values.values()
    ]
    attribute_counts: Counter = Counter()
    for sale in sales:
        names: dict[str, str] = {}
        for fact in sorted(data.analytics.attributes, key=lambda a: (a.observed_at, a.ingested_at)):
            if (
                fact.gift_id == sale.gift_id
                and fact.source == "telegram"
                and known(
                    fact.observed_at,
                    fact.ingested_at,
                    sale.event_at,
                )
            ):
                names[fact.kind] = fact.name
        for kind, name in names.items():
            attribute_counts[(sale.collection_id, kind, name)] += 1
    last_sale = max((s.event_at for s in sales), default=None)
    return {
        "as_of": at,
        "coverage": "observed_only_partial",
        "market_volume": None,
        "real_market_liquidity": None,
        "complete": False,
        "confirmed_sales_count": len(sales),
        "confirmed_listing_executions": len(executions),
        "observed_listings": len(lives),
        "observed_unique_gifts": len(gifts),
        "ambiguous_delistings": sum(
            life.current_listing_state == "MISSING_UNCONFIRMED" for life in lives
        ),
        "active_censored_listings": sum(
            "ACTIVE_CENSORED" in life.classifications for life in lives
        ),
        "relisted_listings": sum(life.relisting_count > 0 for life in lives),
        "relisting_rate_observed": D(sum(life.relisting_count > 0 for life in lives)) / len(lives)
        if lives
        else None,
        "repricing_events": sum(life.repricing_count for life in lives),
        "price_changes_per_observed_listing": D(sum(life.repricing_count for life in lives))
        / len(lives)
        if lives
        else None,
        "median_observed_listing_age_seconds": median(ages) if ages else None,
        "time_from_first_observation_to_confirmed_sale": {
            "count": len(times),
            "unit": "seconds",
            "actual_time_to_sale": None,
            "p25": quantile(times, D(".25")) if times else None,
            "median": median(times) if times else None,
            "p75": quantile(times, D(".75")) if times else None,
            "basis": "lower_bound_from_first_observation_actual_listed_at_unknown",
        },
        "confirmed_sales_per_collection": dict(Counter(s.collection_id for s in sales)),
        "confirmed_sales_per_attribute_cohort": [
            {"collection_id": c, "kind": k, "attribute": n, "confirmed_sales_count": count}
            for (c, k, n), count in sorted(attribute_counts.items())
        ],
        "last_confirmed_sale_event_at": last_sale,
        "last_confirmed_sale_age_seconds": (at - last_sale).total_seconds() if last_sale else None,
        "confirmed_sales_per_observed_gift": D(len(sales)) / len(gifts) if gifts else None,
        "sale_through": rates,
        "current_ask_median_proxy_by_currency": asks,
        "provider_fiat_anchors": anchors,
        "limitations": [
            "official_last_sale_feed_is_not_full_trade_tape",
            "partial_scans_do_not_create_disappearance_or_sale",
            "no_verified_negative_labels_from_discrete_observations",
            "native_execution_price_offer_auction_fees_unknown",
        ],
    }


def executable_value(
    data: SalesDataset,
    at: datetime,
    currency: str,
    policy: SalePolicy | None = None,
) -> dict:
    policy = policy or SalePolicy()
    sales = visible_sales(data, at)
    native = []
    for s in sales:
        value = execution_price(s, list(data.analytics.quotes), at, policy)
        if value is not None and s.receipt and s.receipt.currency == currency:
            native.append(value)
    result = liquidity(data, at, policy)
    return {
        "as_of": at,
        "currency": currency,
        "research_only": True,
        "status": "UNAVAILABLE",
        "horizons": [
            {
                "horizon_seconds": horizon,
                "estimate": None,
                "lower": None,
                "upper": None,
                "evidence_count": sum(known(v.observed_at, v.ingested_at, at) for v in data.values),
                "confirmed_sale_count": len(sales),
                "confirmed_native_execution_count": len(native),
                "data_age_seconds": min(
                    ((at - s.observed_at).total_seconds() for s in sales), default=None
                ),
                "coverage": "observed_only_partial",
                "confidence": "UNAVAILABLE",
                "exit_probability": None,
                "limitations": [
                    "no_chronologically_validated_exit_probability_or_liquidity_model",
                    "provider_fiat_anchors_not_native_execution_prices",
                    "fees_unknown_no_fx_conversion",
                ],
            }
            for horizon in HORIZONS
        ],
        "confirmed_native_sale_price_distribution": {
            "count": len(native),
            "status": "LOW_CONFIDENCE"
            if len(native) >= policy.minimum_sample
            else "INSUFFICIENT_HISTORY",
            "median": median(native) if native else None,
            "p25": quantile(native, D(".25")) if native else None,
            "p75": quantile(native, D(".75")) if native else None,
            "basis": "receipt_prices_not_a_horizon_executable_value",
        },
        "provider_fiat_anchors": result["provider_fiat_anchors"],
    }


def attribute_premiums(
    data: SalesDataset,
    at: datetime,
    currency: str,
    policy: SalePolicy | None = None,
) -> dict:
    """Receipt-only native prices; robust shrinkage within one collection and currency."""
    policy = policy or SalePolicy()
    collections = {
        q.collection_id for q in data.analytics.quotes if known(q.observed_at, q.ingested_at, at)
    }
    if len(collections) > 1:
        return {
            "currency": currency,
            "premiums": [],
            "status": "UNAVAILABLE",
            "reason": "single_verified_collection_required",
        }
    ordered_attributes = sorted(
        data.analytics.attributes, key=lambda a: (a.observed_at, a.ingested_at)
    )

    def attributes_for(gift_id: str, source: str, moment: datetime) -> dict[str, str]:
        result: dict[str, str] = {}
        for a in ordered_attributes:
            if (
                a.gift_id == gift_id
                and a.source == source
                and known(
                    a.observed_at,
                    a.ingested_at,
                    moment,
                )
            ):
                result[a.kind] = a.name
        return result

    samples: list[tuple[str, dict[str, str], Decimal]] = []
    for sale in visible_sales(data, at):
        price = execution_price(sale, list(data.analytics.quotes), at, policy)
        if price is None or not sale.receipt or sale.receipt.currency != currency:
            continue
        listing = next(
            (q for q in data.analytics.quotes if q.listing_id == sale.receipt.listing_id), None
        )
        attrs = attributes_for(sale.gift_id, listing.source, sale.event_at) if listing else {}
        samples.append((sale.gift_id, attrs, price))
    asks: dict[str, tuple[dict[str, str], Decimal]] = {}
    for life in reconstruct(data, at, policy):
        if (
            life.currency != currency
            or life.current_listing_state != "OBSERVED_LISTED"
            or (life.listing_price is None)
        ):
            continue
        current = asks.get(life.gift_id)
        if current is None or life.listing_price < current[1]:
            asks[life.gift_id] = (life.attributes, life.listing_price)
    kinds = ("model", "backdrop", "symbol")
    combinations = (
        ("model",),
        ("backdrop",),
        ("symbol",),
        ("model", "backdrop"),
        ("model", "symbol"),
        ("backdrop", "symbol"),
        kinds,
    )
    overall_by_gift = {s[0]: s[2] for s in samples}
    overall = median(list(overall_by_gift.values())) if overall_by_gift else None
    ask_overall = median([a[1] for a in asks.values()]) if asks else None
    rows = []
    for combination in combinations:
        groups: dict[tuple[str, ...], list[tuple[str, Decimal]]] = {}
        for gid, attrs, price in samples:
            if all(k in attrs for k in combination):
                groups.setdefault(tuple(attrs[k] for k in combination), []).append((gid, price))
        ask_groups: dict[tuple[str, ...], list[Decimal]] = {}
        for attrs, price in asks.values():
            if all(k in attrs for k in combination):
                ask_groups.setdefault(tuple(attrs[k] for k in combination), []).append(price)
        for labels in sorted(groups.keys() | ask_groups.keys()):
            values = groups.get(labels, [])
            # Repeated sales of one gift do not create independent comparables.
            by_gift = {gid: price for gid, price in values}
            count = len(by_gift)
            eligible = count >= policy.minimum_sample and overall is not None and overall > 0
            ask_prices = ask_groups.get(labels, [])
            ask_eligible = (
                len(ask_prices) >= policy.minimum_sample
                and ask_overall is not None
                and (ask_overall > 0)
            )
            weight = D(count) / (count + policy.premium_prior_sample)
            raw = median(list(by_gift.values())) / overall - 1 if eligible and overall else None
            rows.append(
                {
                    "attributes": dict(zip(combination, labels, strict=True)),
                    "confirmed_native_gifts": count,
                    "status": "LOW_CONFIDENCE" if eligible else "INSUFFICIENT_HISTORY",
                    "shrunk_native_sale_premium_fraction": raw * weight
                    if raw is not None
                    else None,
                    "shrinkage_weight": weight,
                    "observed_ask_gifts": len(ask_prices),
                    "ask_premium_fraction_proxy": median(ask_prices) / ask_overall - 1
                    if ask_eligible and ask_overall
                    else None,
                    "ask_premium_status": "LOW_CONFIDENCE"
                    if ask_eligible
                    else "INSUFFICIENT_HISTORY",
                    "ask_premium_basis": "separate_observed_ask_proxy_not_confirmed_sale_premium",
                }
            )
    return {
        "currency": currency,
        "basis": "confirmed_native_receipt_prices_only",
        "minimum_sample": policy.minimum_sample,
        "status": "LOW_CONFIDENCE"
        if any(r["status"] == "LOW_CONFIDENCE" for r in rows)
        else "INSUFFICIENT_HISTORY",
        "premiums": rows,
        "coverage": "observed_only_partial",
    }
