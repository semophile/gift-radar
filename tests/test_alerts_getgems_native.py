"""Native alerts do not require fabricated Telegram/canonical identities."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.alerts.config import AlertSettings, NotificationPolicy
from app.alerts.outcomes import native_outcome
from app.alerts.policy import cooldown_result
from app.alerts.render import message
from app.alerts.repository import new_decisions
from app.alerts.snapshot import freeze_native
from app.alerts.worker import valid_decision
from app.domain import utcnow


def sample():
    at = utcnow()
    key = uuid4()
    return at, {
        "id": str(key),
        "market": "getgems",
        "basis": "getgems_provider_liquidity",
        "source_asset_id": "native-asset",
        "source_collection_id": "native-collection",
        "ask": "10",
        "currency": "TON",
        "knowledge_cutoff": at.isoformat(),
        "observed_at": at.isoformat(),
        "ingested_at": at.isoformat(),
        "listing_url": "https://getgems.io/collection/native-collection/native-asset",
        "opportunity": {"decision": "WATCH"},
        "liquidity_decision": "LIQUID_WATCH",
        "freshness_seconds": 300,
        "liquidity": {"windows": {"1h": {"sales_count": 12}}},
    }


def test_native_valid_without_canonical_ids_and_immutable_freeze():
    at, payload = sample()
    row = SimpleNamespace(
        id=payload["id"],
        version="getgems-liquidity-v1",
        payload=payload,
        observed_at=at,
        ingested_at=at,
        gift_id=None,
    )
    assert valid_decision(row, at)
    frozen = freeze_native(payload)
    payload["liquidity"]["windows"]["1h"]["sales_count"] = 99
    assert frozen["liquidity"]["windows"]["1h"]["sales_count"] == 12
    assert "gift_id" not in frozen
    rendered = message(frozen, uuid4())
    assert "SOLD за час: 12" in rendered["text"]
    assert "PAPER ONLY" in rendered["text"]
    assert rendered["reply_markup"]["inline_keyboard"][0][0]["url"] == frozen["listing_url"]
    assert not any(
        "callback_data" in b for r in rendered["reply_markup"]["inline_keyboard"] for b in r
    )
    assert (
        cooldown_result(frozen, frozen, at, at + timedelta(hours=2), NotificationPolicy())[0]
        is False
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_asset_id", "other"),
        ("freshness_seconds", 0),
        ("listing_url", "https://getgems.io/"),
        ("market", "portals"),
    ],
)
def test_native_invalid_identity_url_or_freshness(field, value):
    at, payload = sample()
    payload[field] = value
    assert not valid_decision(
        SimpleNamespace(
            id=payload["id"],
            payload=payload,
            version="getgems-liquidity-v1",
            observed_at=at,
            ingested_at=at,
        ),
        at,
    )


@pytest.mark.parametrize(
    "kind,status",
    [
        ("history_sold", "provider_sold_unverified"),
        ("history_cancelSale", "provider_cancelled"),
        ("history_putUpForSale", "provider_repriced"),
    ],
)
def test_forward_native_events_three_clocks_and_no_execution(kind, status):
    at, payload = sample()
    later = at + timedelta(hours=1)
    row = SimpleNamespace(
        id=uuid4(),
        source="getgems",
        source_asset_id="native-asset",
        source_collection_id="native-collection",
        event_at=at + timedelta(minutes=1),
        observed_at=at + timedelta(minutes=2),
        ingested_at=at + timedelta(minutes=3),
        kind=kind,
        payload={"data": {"typeData": {"currency": "TON", "priceNano": "9000000000"}}},
    )
    result = native_outcome(payload, [row], at, later)
    assert result["listing_status"] == status
    assert result["execution"] is False and result["execution_price"] is None
    row.ingested_at = later + timedelta(seconds=1)
    assert native_outcome(payload, [row], at, later)["listing_status"] == "CENSORED_UNKNOWN"
    row.ingested_at = row.observed_at
    row.event_at = at - timedelta(seconds=1)
    assert native_outcome(payload, [row], at, later)["listing_status"] == "CENSORED_UNKNOWN"


def test_native_mode_defaults_off():
    assert not AlertSettings(_env_file=None).getgems_liquidity_enabled


def test_getgems_only_bot_setting_does_not_change_global_engine_switch():
    cfg = AlertSettings(_env_file=None, flip_alerts_getgems_only=True)
    assert cfg.getgems_only
    assert not cfg.getgems_liquidity_enabled


def test_native_alert_has_exact_text_link_and_actual_provider_metrics():
    _, payload = sample()
    payload["liquidity"]["windows"]["1h"]["buyers"] = {"unique_known": 4}
    payload["comparables"] = {"sample_size": 8}
    frozen = freeze_native(payload)
    result = message(frozen, uuid4())
    assert "Открыть товар: " + payload["listing_url"] in result["text"]
    assert "покупателей за час: 4" in result["text"]
    assert "Сопоставимых SOLD: 8" in result["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,operator", [(True, " = "), (False, " != ")])
async def test_stream_filters_product_version_without_legacy_replay(enabled, operator):
    from sqlalchemy.dialects import postgresql

    class Session:
        async def scalars(self, statement):
            sql = str(
                statement.compile(
                    dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
                )
            )
            assert "flip_artifacts.version" + operator + "'getgems-liquidity-v1'" in sql
            return SimpleNamespace(all=lambda: [])

    cfg = AlertSettings(_env_file=None, getgems_liquidity_enabled=enabled)
    at = utcnow()
    assert await new_decisions(Session(), cfg, at, at) == []
