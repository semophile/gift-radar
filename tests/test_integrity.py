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


async def test_missing_page_with_count_is_not_complete():
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_api_id=123,
        telegram_api_hash="synthetic",
        telegram_session_string="synthetic",
        request_interval_seconds=0,
    )
    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        disconnect=AsyncMock(),
        invoke=AsyncMock(
            return_value=types.payments.ResaleStarGifts(count=10, gifts=[], chats=[], users=[])
        ),
    )
    batch = await TelegramAdapter(settings, client).get_listings("42")
    assert not batch.complete


def test_decimal_not_binary_float():
    from app.repository import depth_metrics

    metrics = depth_metrics([Decimal("0.1"), Decimal("0.101"), Decimal("0.102")])
    assert metrics["market_depth_1pct"] == 2
    assert metrics["market_depth_2pct"] == 3


async def test_long_flood_wait_blocks_following_cycle():
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_api_id=123,
        telegram_api_hash="synthetic",
        telegram_session_string="synthetic",
        request_interval_seconds=0,
    )
    client = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        disconnect=AsyncMock(),
        invoke=AsyncMock(side_effect=FloodWait(3600)),
    )
    adapter = TelegramAdapter(settings, client)
    with pytest.raises(SourceUnavailable):
        await adapter._call(GetStarGifts(hash=0))
    with pytest.raises(SourceUnavailable, match="cooldown"):
        await adapter._call(GetStarGifts(hash=0))
    assert client.invoke.call_count == 1
