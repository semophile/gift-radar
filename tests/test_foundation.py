from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.domain import GiftIdentity, ListingBatch, ListingObservation
from app.repository import depth_metrics


def observation(**overrides):
    data = dict(
        identity=GiftIdentity(
            source="telegram",
            source_gift_id="99",
            gift_id="99",
            telegram_slug="Gift-1",
            collection_id="42",
            collection="Gift",
            number=1,
        ),
        source_listing_id="99:TON",
        currency="TON",
        raw_price=Decimal(10**9),
        price=Decimal(1),
        price_ton=Decimal(1),
        observed_at=datetime.now(UTC),
    )
    return ListingObservation(**(data | overrides))


def test_live_mode_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_mode="live")


def test_secrets_masked_missing_credentials_disabled():
    cfg = Settings(_env_file=None, telegram_enabled=True, telegram_api_hash="private-example")
    assert not cfg.telegram_configured
    assert "private-example" not in repr(cfg)


@pytest.mark.parametrize(
    "overrides",
    [
        {"price": Decimal("NaN")},
        {"price": Decimal("-1")},
        {"price_ton": Decimal("2")},
        {"observed_at": datetime(2026, 1, 1)},
        {"currency": "XTR", "price_ton": Decimal(1)},
    ],
)
def test_invalid_canonical_data_rejected(overrides):
    with pytest.raises(ValidationError):
        observation(**overrides)


def test_batch_rejects_wrong_scope():
    item = observation()
    with pytest.raises(ValidationError):
        ListingBatch(
            source="other", collection_id="42", observed_at=item.observed_at, listings=(item,)
        )


def test_identity_ignores_display_name():
    gift = observation().identity
    assert gift.canonical_key == gift.model_copy(update={"collection": "Renamed"}).canonical_key
    assert gift.canonical_key != gift.model_copy(update={"telegram_slug": "Gift-2"}).canonical_key


def test_depth_metrics_exact_and_unknown_not_zero():
    values = [Decimal("100"), Decimal("101"), Decimal("102"), Decimal("110"), Decimal("200")]
    metrics = depth_metrics(values)
    assert metrics["floor"] == "100"
    assert metrics["median_top_5"] == "102"
    assert metrics["market_depth_1pct"] == 2
    assert metrics["market_depth_10pct"] == 4
    assert "sales_24h" not in metrics
    assert depth_metrics([]) == {"floor": None, "listed_count": 0}
