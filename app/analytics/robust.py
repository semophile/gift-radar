"""Decimal robust statistics. Suspicious observations remain in raw history."""

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from statistics import median

from app.analytics.models import Outlier, Policy, QuoteFact

D = Decimal


def quantile(values: list[Decimal], probability: Decimal) -> Decimal:
    if not values or not D(0) <= probability <= 1:
        raise ValueError("invalid_quantile")
    ordered = sorted(values)
    index = (len(ordered) - 1) * probability
    left = int(index.to_integral_value(rounding=ROUND_FLOOR))
    fraction = index - left
    right = min(left + 1, len(ordered) - 1)
    return ordered[left] + fraction * (ordered[right] - ordered[left])


@dataclass(frozen=True)
class Screen:
    inliers: tuple[QuoteFact, ...]
    outliers: tuple[Outlier, ...]
    median: Decimal | None
    q25: Decimal | None
    q75: Decimal | None
    mad: Decimal | None
    iqr: Decimal | None
    unique_count: int
    reliable: bool


def screen(quotes: list[QuoteFact], policy: Policy) -> Screen:
    unique: dict[str, Decimal] = {}
    for q in quotes:
        if q.price is not None:
            unique[q.gift_id] = min(unique.get(q.gift_id, q.price), q.price)
    values = list(unique.values())
    if not values:
        return Screen((), (), None, None, None, None, None, 0, False)
    center = median(values)
    q25, q75 = quantile(values, D("0.25")), quantile(values, D("0.75"))
    mad, iqr = median([abs(p - center) for p in values]), q75 - q25
    radius = max(
        policy.outlier_mad_multiplier * mad,
        abs(center) * policy.outlier_relative_floor,
        D("0.000000001"),
    )
    lower, upper = max(D(0), center - radius), center + radius
    iqr_lower, iqr_upper = (
        q25 - policy.outlier_iqr_multiplier * iqr,
        q75 + policy.outlier_iqr_multiplier * iqr,
    )
    annotations = []
    retained = []
    retained_unique: dict[str, Decimal] = {}
    for quote in quotes:
        if quote.price is None:
            continue
        reasons = []
        if len(values) >= policy.outlier_minimum_gifts:
            if quote.price < lower or quote.price > upper:
                reasons.append("median_mad_relative_fence")
            # Zero IQR needs the relative/MAD fallback, never a zero-width fence.
            if iqr > 0 and (quote.price < iqr_lower or quote.price > iqr_upper):
                reasons.append("iqr_fence")
        if reasons:
            annotations.append(
                Outlier(
                    listing_id=quote.listing_id,
                    source_listing_id=quote.source_listing_id,
                    source=quote.source,
                    observed_price=quote.price,
                    reference_median=center,
                    mad=mad,
                    iqr=iqr,
                    lower_fence=lower,
                    upper_fence=upper,
                    reasons=tuple(reasons),
                )
            )
        else:
            retained.append(quote)
            retained_unique[quote.gift_id] = min(
                retained_unique.get(quote.gift_id, quote.price), quote.price
            )
    retained_gifts = {q.gift_id for q in retained}
    excluded_fraction = D(len(unique.keys() - retained_gifts)) / len(unique)
    # A widely split cohort without a defensible majority is unavailable, not a midpoint valuation.
    retained_values = list(retained_unique.values())
    ambiguous = bool(
        retained_values
        and quantile(retained_values, D("0.25")) > 0
        and quantile(retained_values, D("0.75")) / quantile(retained_values, D("0.25")) > 100
    )
    reliable = excluded_fraction <= policy.outlier_max_excluded_fraction and not ambiguous
    return Screen(
        tuple(retained),
        tuple(sorted(annotations, key=lambda o: o.listing_id)),
        center,
        q25,
        q75,
        mad,
        iqr,
        len(unique),
        reliable,
    )
