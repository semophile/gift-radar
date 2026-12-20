"""Consumer UX: frozen facts, open-only links, no debug walls or fake opportunities."""

import copy
from uuid import uuid4

import pytest

from app.alerts import render
from tests.test_alerts import payload


@pytest.mark.parametrize("fn", [render.alert, render.why])
def test_codes_are_humanized_and_decision_never_rewritten(fn):
    s = payload()
    s["opportunity"]["reasons"] = ["BELOW_COMPARABLES"]
    s["opportunity"]["risks"] = ["PARTIAL_OBSERVABLE_MARKET", "NO_VALIDATED_LIQUIDITY_OR_ECONOMICS"]
    frozen = copy.deepcopy(s)
    result = fn(s)
    assert "BELOW_COMPARABLES" not in result and "PARTIAL_OBSERVABLE_MARKET" not in result
    assert "unknown" not in result and "unavailable" not in result
    assert s == frozen
    assert "Цена ниже" in result


def test_onboarding_is_only_onboarding():
    s = render.ONBOARDING
    assert s.startswith("Gift Radar 🔭")
    assert "/status" in s and "/performance" in s
    assert not any(v in s for v in ("SKIP", "TEST", "QUOTE_STALE", "Comparables", "PAPER ONLY"))


@pytest.mark.parametrize("decision,title", [("WATCH", "🔥"), ("STRONG_WATCH", "🚨 STRONG WATCH")])
def test_concise_primary_card_photo_first_and_real_price(decision, title):
    s = payload(decision)
    s.update(display_name="Fresh Socks", number=777)
    s["visual_context"] = {"image_url": "https://i.getgems.io/synthetic.png"}
    result = render.message(s, uuid4())
    assert result["photo"] == s["visual_context"]["image_url"]
    assert result["caption"].startswith(title)
    assert "Fresh Socks #777" in result["caption"]
    assert "10 TON" in result["caption"]
    assert len(result["caption"]) <= 1024
    assert result["caption"].count("⚪") == 1
    assert "unknown" not in result["caption"]
    assert "PAPER ONLY" not in result["caption"]


def test_text_fallback_and_unmistakable_test():
    s = payload("SKIP")
    message = render.message(s, uuid4(), test=True)
    assert "photo" not in message and message["text"].startswith("🧪 TEST — НЕ СИГНАЛ")
    assert "SKIP" not in message["text"] and "10 TON" not in message["text"]
    assert render.message(payload(), uuid4()).get("text")


def test_research_card_shows_reference_discount_and_exact_verified_primary_link():
    s = payload()
    s["listing_url"] = "https://getgems.io/nft/synthetic-exact-item"
    s["market_links"] = {
        "items": [
            {
                "source": "getgems",
                "url": s["listing_url"],
                "ask": "10",
                "currency": "TON",
            }
        ]
    }
    s["ask_comparables"] = {
        "estimate_ask_proxy": {"value": "12.5"},
        "discount_fraction_proxy": {"value": "0.2"},
    }
    result = render.message(s, uuid4())
    assert "12.5 TON" in result["text"] and "20%" in result["text"]
    assert "Прибыль и срок продажи неизвестны" in result["text"]
    assert any(
        b.get("url") == s["listing_url"]
        for row in result["reply_markup"]["inline_keyboard"]
        for b in row
    )


def test_no_unknown_wall_and_debug_is_explicit():
    state = {"status": "DEGRADED", "core": {"health": {}}, "watch_today": None}
    result = render.status(state)
    assert "временно недоступен" in result
    assert "unknown" not in result and "TONAPI:" not in result
    s = payload()
    s["opportunity"]["risks"] = ["QUOTE_STALE"]
    assert "QUOTE_STALE" in render.debug(s)
    assert "QUOTE_STALE" not in render.why(s)
    assert "32D" not in render.visual(s) and "CLIP" not in render.visual(s)


@pytest.mark.parametrize(
    "seconds,result", [(300, "5 мин назад"), (7200, "2 ч назад"), (259200, "3 дн назад")]
)
def test_human_times(seconds, result):
    assert render.age(seconds) == result


def test_weak_collection_comparables_are_not_padded():
    s = payload()
    s["comparables"]["items"] = [{"tier": "E", "price": "100000", "currency": "TON"}] * 50
    result = render.comparables(s)
    assert "Точных аналогов пока недостаточно" in result and "100000" not in result
    s["comparables"]["items"] = [
        {"tier": "A", "price": "10", "currency": "TON", "source": "getgems", "age_seconds": 300}
    ] * 20
    result = render.comparables(s)
    assert result.count("10 TON") == 5 and "5 мин назад" in result
    assert "Tier" not in result and "age seconds" not in result


def test_outcomes_are_short_and_transfer_is_not_sale():
    result = render.outcome({"transfer": True, "execution": False, "execution_price": None})
    assert "перенос NFT" in result and "Цена сделки пока неизвестна" in result
    assert "✅" not in result and "unknown" not in result
    result = render.outcome({"listing_status": "missing_unconfirmed"})
    assert "не подтверждение продажи" in result and "✅" not in result


def test_market_buttons_are_exact_current_open_only():
    s = payload()
    s["market_links"] = {
        "items": [
            {
                "source": "getgems",
                "url": "https://getgems.io/nft/exact-id",
                "ask": "21.8",
                "currency": "TON",
            },
            {
                "source": "portals",
                "url": "https://portal-market.com/gift/exact-uuid",
                "ask": "22.4",
                "currency": "TON",
            },
        ]
    }
    result = render.message(s, uuid4())
    assert "Где ещё есть:" in result["text"] and "Getgems — 21.8 TON" in result["text"]
    buttons = [b for row in result["reply_markup"]["inline_keyboard"] for b in row if "url" in b]
    assert {b["url"] for b in buttons} == {i["url"] for i in s["market_links"]["items"]}
    assert all(set(b) == {"text", "url"} for b in buttons)
    assert all("callback_data" not in b and "web_app" not in b for b in buttons)
    s["market_links"] = {"items": [s["market_links"]["items"][0]]}
    buttons = [
        b
        for row in render.message(s, uuid4())["reply_markup"]["inline_keyboard"]
        for b in row
        if "url" in b
    ]
    assert buttons[0]["text"] == "🔗 Открыть на Getgems"
    s["market_links"] = {"items": []}
    s["listing_url"] = "https://getgems.io/nft/stale-original"
    assert not any(
        "url" in b
        for row in render.message(s, uuid4())["reply_markup"]["inline_keyboard"]
        for b in row
    )
