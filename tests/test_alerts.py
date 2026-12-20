"""Synthetic private Bot API contracts; no network and no market actions."""

import copy
import logging
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.alerts import render
from app.alerts.config import AlertSettings, NotificationPolicy
from app.alerts.outcomes import checkpoints, semantic_key
from app.alerts.policy import cooldown_result, eligible, material_change
from app.alerts.read_models import forward_performance
from app.alerts.snapshot import compact
from app.alerts.transport import METHODS, BotApi
from app.domain import utcnow

TOKEN = "1234567890:" + "synthetic_not_a_real_secret_1234567890"


def config(**kw):
    return AlertSettings(
        _env_file=None,
        flip_alerts_bot_token=TOKEN,
        flip_alerts_chat_id=12345,
        flip_alerts_enabled=True,
        **kw,
    )


def payload(decision="WATCH"):
    return {
        "gift_id": str(uuid4()),
        "listing_id": str(uuid4()),
        "ask": "10",
        "currency": "TON",
        "number": 42,
        "market": "getgems",
        "knowledge_cutoff": utcnow().isoformat(),
        "opportunity": {
            "decision": decision,
            "reasons": ["SYNTHETIC_REASON"],
            "risks": [],
            "score": {"value": None, "factors": {}},
            "confidence": {"score": None},
        },
        "comparables": {"items": [], "groups": {}},
        "competition": {},
        "versions": {},
    }


@pytest.mark.parametrize(
    "decision,result",
    [
        ("WATCH", True),
        ("STRONG_WATCH", True),
        ("SKIP", False),
        (None, False),
        ("unavailable", False),
    ],
)
def test_upstream_eligibility_only(decision, result):
    assert eligible(payload(decision), NotificationPolicy()) is result
    assert eligible(payload(decision), NotificationPolicy(minimum_decision="STRONG_WATCH")) is (
        decision == "STRONG_WATCH"
    )


def test_config_secret_and_empty():
    assert TOKEN not in repr(config())
    assert TOKEN not in config().model_dump_json()
    assert not AlertSettings(_env_file=None, flip_alerts_bot_token="").configured
    with pytest.raises(ValidationError) as error:
        AlertSettings(_env_file=None, flip_alerts_bot_token="bad-private-value")
    assert "bad-private-value" not in str(error.value)


@pytest.mark.parametrize(
    "kind", ["price", "upgrade", "evidence", "verified", "competition", "risk"]
)
def test_versioned_material_changes(kind):
    old = payload()
    new = copy.deepcopy(old)
    if kind == "price":
        new["ask"] = "9"
    if kind == "upgrade":
        new["opportunity"]["decision"] = "STRONG_WATCH"
    if kind == "evidence":
        new["comparables"]["items"] = [{"logical_id": str(i)} for i in range(5)]
    if kind == "verified":
        new["comparables"]["groups"] = {"verified_price": {"summary": {"unique_gifts": 3}}}
    if kind == "competition":
        old["competition"]["cheaper_comparable_count"] = 4
        new["competition"]["cheaper_comparable_count"] = 2
    if kind == "risk":
        new["opportunity"]["risks"] = ["IDENTITY_CONFLICT"]
    assert material_change(old, new, NotificationPolicy())
    assert cooldown_result(old, new, utcnow(), utcnow(), NotificationPolicy())[0]


def test_routine_and_identical_cooldown():
    old = payload()
    new = copy.deepcopy(old)
    now = utcnow()
    new["knowledge_cutoff"] = (now + timedelta(minutes=1)).isoformat()
    assert not cooldown_result(old, new, now - timedelta(days=1), now, NotificationPolicy())[0]
    new["ask"] = "9.99"
    assert not cooldown_result(old, new, now, now, NotificationPolicy())[0]
    assert cooldown_result(old, new, now - timedelta(hours=2), now, NotificationPolicy())[0]


def test_compact_and_render_are_bounded_and_immutable():
    s = payload()
    s["comparables"]["items"] = [{"logical_id": str(i), "tier": "A"} for i in range(30)]
    s["ask_comparables"] = {"comparables": [{"ask": {"value": 1}}] * 30}
    frozen = copy.deepcopy(s)
    small = compact(s)
    assert len(small["comparables"]["items"]) == 5
    assert small["ask_comparables"]["sample_size"] == 30
    assert len(small["notification_evidence_keys"]) == 30
    for fn in (render.alert, render.why, render.comparables, render.visual):
        assert len(fn(small)) <= 3800
    assert s == frozen
    assert "30" not in render.alert(small)  # Internal comparable counts are not a headline.
    assert "unknown" not in render.outcome({})
    assert "Новых достоверных наблюдений" in render.outcome({})
    assert "TEST — НЕ СИГНАЛ" in render.alert(small, test=True)


@pytest.mark.parametrize(
    "url",
    [
        "http://getgems.io/x",
        "https://evil.example/x",
        "https://getgems.io:bad/x",
        "https://getgems.io/x?token=secret",
        "https://api.telegram.org/bot/x",
        "https://t.me/guessed",
        "https://user:pass@getgems.io/x",
        None,
    ],
)
def test_bad_gift_links_omitted(url):
    assert render.gift_url(url) is None
    assert all(
        "url" not in b for row in render.keyboard(uuid4(), url)["inline_keyboard"] for b in row
    )


def test_actual_link_and_safe_callbacks():
    url = "https://t.me/nft/FreshSocks-42"
    kb = render.keyboard(uuid4(), url)
    assert kb["inline_keyboard"][-1][0]["url"] == url
    for row in kb["inline_keyboard"]:
        for b in row:
            assert len(b.get("callback_data", "").encode()) <= 64
            assert not any(x in b["text"].lower() for x in ("buy", "sell", "wallet"))
    assert TOKEN not in render.safe(TOKEN)


@pytest.mark.parametrize(
    "method",
    [
        "deleteMessage",
        "setWebhook",
        "transferGift",
        "sendInvoice",
        "buyGift",
        "sellGift",
        "signTransaction",
    ],
)
async def test_write_and_unneeded_methods_denied(method):
    api = BotApi(
        config(), transport=httpx.MockTransport(lambda r: pytest.fail("no HTTP")), interval=0
    )
    try:
        assert (await api.request(method)).code == "BOT_METHOD_DENIED"
    finally:
        await api.close()


@pytest.mark.parametrize(
    "code,parameters,status,reason",
    [
        (429, {"retry_after": 31}, "RETRY", "BOT_RATE_LIMITED"),
        (403, {}, "BLOCKED", "BOT_CHAT_NOT_READY"),
        (401, {}, "BLOCKED", "BOT_AUTH_REJECTED"),
        (503, {}, "RETRY", "BOT_SERVER_UNAVAILABLE"),
        (429, None, "RETRY", "BOT_RATE_LIMITED"),
    ],
)
async def test_safe_bot_errors(code, parameters, status, reason, caplog):
    def respond(request):
        assert request.url.host == "api.telegram.org"
        assert TOKEN not in request.content.decode()
        return httpx.Response(
            code,
            json={
                "ok": False,
                "error_code": code,
                "parameters": parameters,
                "description": "private body must not be logged",
            },
        )

    caplog.set_level(logging.DEBUG)
    api = BotApi(config(), transport=httpx.MockTransport(respond), interval=0)
    try:
        result = await api.request("sendMessage", {"chat_id": 12345, "text": "TEST"})
        assert (result.status, result.code) == (status, reason)
        if code == 429:
            assert result.retry_after == (31 if parameters else 60)
        assert TOKEN not in caplog.text and "private body" not in caplog.text
        assert TOKEN not in repr(result)
    finally:
        await api.close()


@pytest.mark.parametrize(
    "error,status",
    [(httpx.ReadTimeout, "UNKNOWN"), (httpx.ConnectError, "RETRY"), (httpx.WriteError, "UNKNOWN")],
)
async def test_timeouts_do_not_expose_token_or_claim_definite_failure(error, status):
    def respond(r):
        raise error("secret request URL must never be logged", request=r)

    api = BotApi(config(), transport=httpx.MockTransport(respond), interval=0)
    try:
        assert (
            await api.request("sendMessage", {"chat_id": 12345, "text": "TEST"})
        ).status == status
    finally:
        await api.close()


async def test_private_allowlist_payload_and_photo_guard():
    api = BotApi(
        config(), transport=httpx.MockTransport(lambda r: pytest.fail("no HTTP")), interval=0
    )
    try:
        assert (
            await api.request("sendMessage", {"chat_id": 999, "text": "x"})
        ).code == "BOT_CHAT_DENIED"
        assert (
            await api.request("sendMessage", {"chat_id": 12345, "text": TOKEN})
        ).code == "BOT_SECRET_IN_PAYLOAD"
        assert (
            await api.request("sendPhoto", {"chat_id": 12345, "photo": "https://evil.example/x"})
        ).status == "BLOCKED"
        assert (
            await api.request(
                "sendMessage", {"chat_id": 12345, "text": "x", "reply_parameters": {"chat_id": 999}}
            )
        ).code == "BOT_REPLY_CHAT_DENIED"
        assert set(METHODS) == {
            "getMe",
            "getWebhookInfo",
            "getUpdates",
            "sendMessage",
            "sendPhoto",
            "answerCallbackQuery",
        }
    finally:
        await api.close()


def test_horizons_and_forward_statistics_are_not_pnl():
    at = utcnow()
    sent = at - timedelta(hours=7)
    assert checkpoints(sent, at, [3600], NotificationPolicy().horizons) == [21600]
    s = payload()
    root = str(uuid4())
    result = forward_performance(
        [{"id": root, "snapshot": s, "sent_at": sent.isoformat()}],
        [
            {
                "root_alert_id": root,
                "outcome": {
                    "as_of": at.isoformat(),
                    "transfer": True,
                    "execution": False,
                    "execution_price": None,
                    "matured_horizons": [3600],
                    "observation_status": "CENSORED_UNKNOWN",
                    "ask_change_fraction": None,
                },
            },
            {"root_alert_id": "UNSENT_TEST", "outcome": {"execution": True}},
        ],
        at,
        NotificationPolicy().horizons,
    )
    assert result["alerts"] == 1 and result["transfers"] == 1 and result["executions"] == 0
    assert result["matured"] == 1 and result["censored"] == 1
    assert result["median_ask_change"] is None and result["paper_pnl"] == "unavailable"
    assert result["by_reason"]["SYNTHETIC_REASON"]["sample"] == 1
    assert semantic_key({"ask_after": 1, "as_of": "a"}) == semantic_key(
        {"ask_after": 1, "as_of": "b"}
    )
