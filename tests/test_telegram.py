"""Synthetic TL fixtures: no captured accounts, credentials, or marketplace data."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pyrogram.errors import FloodWait
from pyrogram.raw import types
from pyrogram.raw.functions.payments import GetStarGifts

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.config import Settings


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_api_id=123,
        telegram_api_hash="synthetic",
        telegram_session_string="synthetic",
        request_interval_seconds=0,
        max_retries=0,
    )


@pytest.fixture
def gift():
    return types.StarGiftUnique(
        id=99,
        gift_id=42,
        title="Synthetic Gift",
        slug="SyntheticGift-1",
        num=1,
        attributes=[
            types.StarGiftAttributeModel(
                name="Synthetic",
                document=types.DocumentEmpty(id=7),
                rarity=types.StarGiftAttributeRarity(permille=25),
            )
        ],
        availability_issued=1,
        availability_total=10,
        resell_amount=[
            types.StarsTonAmount(amount=1234567890),
            types.StarsAmount(amount=15, nanos=500000000),
        ],
    )


def page(gifts, offset=None):
    return types.payments.ResaleStarGifts(
        count=len(gifts), gifts=gifts, chats=[], users=[], next_offset=offset
    )


def adapter(settings, responses):
    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        invoke=AsyncMock(side_effect=responses),
        disconnect=AsyncMock(),
    )
    return TelegramAdapter(settings, client), client


async def test_disabled_never_connects():
    obj, client = adapter(Settings(_env_file=None), [])
    assert await obj.healthcheck() == "disabled"
    with pytest.raises(SourceUnavailable):
        await obj.get_collections()
    client.connect.assert_not_called()


async def test_currency_identity_rarity(settings, gift):
    obj, client = adapter(settings, [page([gift])])
    batch = await obj.get_listings("42")
    assert batch.complete
    ton, stars = batch.listings
    assert ton.price == Decimal("1.234567890")
    assert ton.raw_price == Decimal(1234567890)
    assert stars.price == Decimal("15.5") and stars.price_ton is None
    assert ton.source_listing_id != stars.source_listing_id
    assert ton.attributes[0].rarity_permille == 25
    assert ton.identity.collection_id == "42" and ton.identity.gift_id == "99"
    assert ton.observed_at <= batch.observed_at
    assert client.invoke.call_args.kwargs["retries"] == 1
    assert client.invoke.call_args.kwargs["retry_delay"] == 0


@pytest.mark.parametrize("second", ["repeat", "malformed", "timeout", "flood"])
async def test_partial_preserved(settings, gift, second):
    response = {
        "repeat": page([gift], "again"),
        "malformed": SimpleNamespace(gifts=None),
        "timeout": TimeoutError(),
        "flood": FloodWait(99),
    }[second]
    obj, _ = adapter(settings, [page([gift], "again"), response])
    batch = await obj.get_listings("42")
    assert not batch.complete and len(batch.listings) == 2


async def test_page_cap(settings, gift):
    settings.max_pages = 1
    obj, _ = adapter(settings, [page([gift], "more")])
    assert not (await obj.get_listings("42")).complete


async def test_allowlist(settings):
    obj, client = adapter(settings, [])
    with pytest.raises(SourceUnavailable, match="allowlist"):
        await obj._call(object())
    client.connect.assert_not_called()


async def test_bounded_timeout(settings):
    settings.request_timeout_seconds = 0.01
    obj, client = adapter(settings, [])

    async def slow(*args, **kwargs):
        await asyncio.sleep(1)

    client.invoke.side_effect = slow
    with pytest.raises(SourceUnavailable, match="timed out"):
        await obj._call(GetStarGifts(hash=0))


async def test_adapter_sends_one_rpc_with_installed_kurigram_attempt_semantics(settings):
    from pyrogram.session.session import Session

    started = asyncio.Event()
    started.set()
    result = SimpleNamespace(gifts=[])
    sdk = SimpleNamespace(is_started=started, WAIT_TIMEOUT=1, send=AsyncMock(return_value=result))

    async def invoke(query, **kwargs):
        return await Session.invoke(sdk, query=query, **kwargs)

    obj, client = adapter(settings, [])
    client.invoke.side_effect = invoke
    assert await obj.get_collections() == []
    sdk.send.assert_awaited_once()


async def test_adapter_outer_retry_bounds_actual_sdk_send_attempts(settings, monkeypatch):
    from pyrogram.session.session import Session

    settings.max_retries = 1
    monkeypatch.setattr("app.adapters.telegram.asyncio.sleep", AsyncMock())
    started = asyncio.Event()
    started.set()
    sdk = SimpleNamespace(
        is_started=started, WAIT_TIMEOUT=1,
        send=AsyncMock(side_effect=[TimeoutError(), SimpleNamespace(gifts=[])]),
    )

    async def invoke(query, **kwargs):
        return await Session.invoke(sdk, query=query, **kwargs)

    obj, client = adapter(settings, [])
    client.invoke.side_effect = invoke
    assert await obj.get_collections() == []
    assert sdk.send.await_count == 2


async def test_retry_and_safe_error(settings, monkeypatch):
    settings.max_retries = 1
    monkeypatch.setattr("app.adapters.telegram.asyncio.sleep", AsyncMock())
    obj, client = adapter(settings, [FloodWait(1), RuntimeError("secret_session")])
    with pytest.raises(SourceUnavailable) as error:
        await obj.get_collections()
    assert "secret_session" not in str(error.value)
    assert client.invoke.call_count == 2


async def test_unauthorized_no_login(settings):
    obj, client = adapter(settings, [])
    client.connect.return_value = False
    assert await obj.healthcheck() == "unavailable"
    client.invoke.assert_not_called()
    client.disconnect.assert_awaited_once()


async def test_malformed_currency(settings, gift):
    gift.resell_amount = [types.StarsAmount(amount=1, nanos=10**9)]
    obj, _ = adapter(settings, [page([gift])])
    batch = await obj.get_listings("42")
    assert not batch.complete and not batch.listings


async def test_non_numeric_rarity(settings, gift):
    gift.attributes[0].rarity = types.StarGiftAttributeRarityRare()
    obj, _ = adapter(settings, [page([gift])])
    assert (await obj.get_listings("42")).listings[0].attributes[0].rarity_permille is None
