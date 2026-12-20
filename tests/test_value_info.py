"""Deterministic TL metadata fixtures, with no accounts or captured credentials."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pyrogram.raw.functions.payments import GetUniqueStarGiftValueInfo
from pyrogram.raw.types.payments import UniqueStarGiftValueInfo

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.config import Settings
from app.domain import ProviderGiftValue, utcnow
from app.value_info.worker import enrichment_once

AT = datetime(2026, 1, 1, tzinfo=UTC)


def raw_value(**changes):
    fields = {
        "currency": "USD",
        "value": 2500,
        "initial_sale_date": int(AT.timestamp()),
        "initial_sale_stars": 100,
        "initial_sale_price": 130,
        "floor_price": 2000,
        "average_price": 2600,
        "listed_count": 10,
        "fragment_listed_count": 0,
        "fragment_listed_url": "https://fragment.com/gifts/SyntheticGift",
        "last_sale_date": int((AT + timedelta(hours=1)).timestamp()),
        "last_sale_price": 2300,
    }
    fields.update(changes)
    return UniqueStarGiftValueInfo(**fields)


def value(**changes):
    return TelegramAdapter._value_info(raw_value(**changes), "SyntheticGift-1")


def configured():
    return Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_api_id=123,
        telegram_api_hash="synthetic",
        telegram_session_string="synthetic",
        request_interval_seconds=0,
        max_retries=0,
    )


def test_fiat_minor_units_are_exact_and_no_conversion_or_personal_data():
    result = value(value=2**63 - 1, value_is_average=True, last_sale_on_fragment=True)
    assert result.value_minor == 2**63 - 1
    assert result.currency == "USD" and result.value_is_average
    assert result.last_sale.venue == "fragment"
    assert result.last_sale.price_minor == 2300
    payload = result.model_dump_json()
    for absent in ("user", "token", "price_ton", "seller"):
        assert absent not in payload
    assert not TelegramAdapter.capabilities.supports_sales_history


def test_fragment_link_keeps_only_known_public_host_path_without_secrets():
    result = value(
        fragment_listed_url="https://private:secret@fragment.com/gifts/Synthetic?token=private#private"
    )
    assert result.fragment_listed_url == "https://fragment.com/gifts/Synthetic"
    for link in (
        "https://other.example/gifts/private",
        "javascript:private",
        "https://fragment.com/account/private",
    ):
        assert value(fragment_listed_url=link).fragment_listed_url is None


def test_missing_optional_fields_remain_unknown_and_false_flag_does_not_guess_venue():
    result = value(
        last_sale_date=None,
        last_sale_price=None,
        floor_price=None,
        average_price=None,
        listed_count=None,
        fragment_listed_count=None,
        fragment_listed_url=None,
    )
    assert result.last_sale is None and result.floor_price_minor is None
    assert result.listed_count is None
    assert value().last_sale.venue == "not_fragment"
    assert value(initial_sale_date=0).initial_sale_at is None


@pytest.mark.parametrize(
    "changes",
    [
        {"currency": "TON"},
        {"currency": "XTR"},
        {"currency": "usd"},
        {"value": -1},
        {"value": True},
        {"value": 2**63},
        {"value": "2500"},
        {"last_sale_date": None},
        {"last_sale_price": None},
        {"last_sale_date": 0},
        {"last_sale_date": True},
        {"last_sale_date": int((utcnow() + timedelta(days=1)).timestamp())},
        {"initial_sale_date": int((utcnow() + timedelta(days=1)).timestamp())},
        {"last_sale_date": int((AT - timedelta(hours=1)).timestamp())},
        {"last_sale_on_fragment": True, "last_sale_date": None, "last_sale_price": None},
        {"last_sale_on_fragment": "private-malformed-value"},
        {"value_is_average": 1},
        {"listed_count": -1},
        {"listed_count": 2**31},
        {"floor_price": 1.5},
    ],
)
def test_malformed_contradictory_or_future_data_rejected_with_safe_error(changes):
    with pytest.raises(SourceUnavailable) as caught:
        value(**changes)
    assert str(caught.value) == "Malformed Telegram value info"
    assert caught.value.__suppress_context__


def test_wrong_type_and_invalid_slug_rejected():
    for body, slug in (
        (SimpleNamespace(user="private"), "SyntheticGift-1"),
        (raw_value(), "invalid?user=private"),
    ):
        with pytest.raises(SourceUnavailable, match="Malformed Telegram value info"):
            TelegramAdapter._value_info(body, slug)


async def test_method_is_read_only_allowlisted_and_uses_existing_client_lock():
    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        invoke=AsyncMock(return_value=raw_value()),
        disconnect=AsyncMock(),
    )
    adapter = TelegramAdapter(configured(), client)
    result = await adapter.get_value_info("SyntheticGift-1")
    assert isinstance(result, ProviderGiftValue)
    query = client.invoke.call_args.args[0]
    assert type(query) is GetUniqueStarGiftValueInfo and query.slug == "SyntheticGift-1"
    client.connect.assert_awaited_once()
    await adapter.get_value_info("SyntheticGift-1")
    client.connect.assert_awaited_once()


async def test_disabled_enrichment_never_accesses_storage_or_session():
    cfg = Settings(_env_file=None)
    adapter = TelegramAdapter(cfg)
    assert await enrichment_once(adapter, None, None, cfg) == "disabled"
    cfg = configured()
    cfg.telegram_value_info_enabled = False
    assert await enrichment_once(TelegramAdapter(cfg), None, None, cfg) == "disabled"
    cfg = configured()
    cfg.collectors_enabled = False
    assert await enrichment_once(TelegramAdapter(cfg), None, None, cfg) == "disabled"
