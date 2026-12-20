"""Official event transitions cannot be manufactured from listings or owners."""

from datetime import datetime

from app.domain import ProviderGiftValue


def official_transition(
    baseline_observed_at: datetime,
    baseline_ingested_at: datetime,
    baseline_last_sale_at: datetime | None,
    value: ProviderGiftValue,
) -> bool:
    if value.last_sale is None or baseline_ingested_at > value.observed_at:
        return False
    event_at = value.last_sale.occurred_at
    return (
        baseline_observed_at < value.observed_at
        and baseline_observed_at < event_at <= value.observed_at
        and (baseline_last_sale_at is None or event_at > baseline_last_sale_at)
    )
