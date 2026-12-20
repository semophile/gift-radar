"""Compact Russian presentation; immutable technical data stays behind /debug."""

import json
from datetime import datetime, timedelta, timezone

from app.alerts.policy import number
from app.alerts.urls import gift_url as gift_url
from app.alerts.urls import safe as safe

SOURCE = {"getgems": "Getgems", "portals": "Portals", "tonnel": "Tonnel", "telegram": "Telegram"}
EMOJI = {"getgems": "💎", "portals": "🟣", "tonnel": "⚫", "telegram": "✈️"}
LABELS = {
    "QUOTE_STALE": "Цена давно не обновлялась.",
    "PARTIAL_OBSERVABLE_MARKET": "Мы видим только часть рынка.",
    "ASKS_NOT_EXECUTABLE_SALES": "Цена объявления не подтверждает цену сделки.",
    "NO_VALIDATED_LIQUIDITY_OR_ECONOMICS": "Пока нельзя надёжно оценить срок и итог продажи.",
    "INSUFFICIENT_LIQUIDITY_HISTORY": "Пока мало данных о скорости продажи.",
    "LIQUIDITY_UNAVAILABLE": "Скорость продажи пока изучается.",
    "LOW_ACTIVE_COMPETITION": "Мало более дешёвых похожих предложений.",
    "SPECIAL_SERIAL": "У подарка необычный номер.",
    "BELOW_COMPARABLES": "Цена ниже похожих предложений.",
    "BELOW_RECENT_COMPARABLES": "Цена ниже недавних похожих предложений.",
    "IDENTITY_INSUFFICIENT_OR_CONFLICT": "Есть вопросы к точности сопоставления подарка.",
    "IDENTITY_CONFLICT": "Есть противоречие в сопоставлении подарка.",
    "SUSPICIOUS_ASK_OUTLIER": "Цена заметно выбивается из остальных.",
    "COMPARABLES_INSUFFICIENT": "Точных аналогов пока недостаточно.",
    "CHEAPER_NEAR_IDENTICAL_ASK_OBSERVED": "Есть более дешёвые близкие предложения.",
    "WASH_RISK_HIGH_OR_UNKNOWN": "Надёжность истории сделок пока не подтверждена.",
    "ECONOMICS_UNAVAILABLE": "Комиссии и итог продажи пока нельзя оценить.",
    "OPPORTUNITY_PROXY_BELOW_EXISTING_THRESHOLDS": "Подарок не прошёл критерии Radar.",
}
ONBOARDING = (
    "Gift Radar 🔭\n\nЯ слежу за рынком Telegram Gifts и сам пришлю подарок, "
    "если Radar посчитает его интересным.\n\nПока система работает в тестовом режиме — "
    "покупки она не совершает.\n\n/status — состояние радара\n"
    "/performance — результаты прошлых сигналов"
)


def price(value):
    n = number(value)
    if n is None:
        return "неизвестна"
    text = format(n, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def age(seconds):
    n = number(seconds)
    if n is None:
        return "время не уточнено"
    m = max(0, int(n)) // 60
    return (
        "только что"
        if m < 1
        else f"{m} мин назад"
        if m < 60
        else f"{m // 60} ч назад"
        if m < 1440
        else f"{m // 1440} дн назад"
    )


def local_time(value):
    try:
        return (
            datetime.fromisoformat(value)
            .astimezone(timezone(timedelta(hours=3)))
            .strftime("%d.%m %H:%M МСК")
        )
    except (ValueError, TypeError):
        return None


def human_codes(codes):
    known = list(dict.fromkeys(LABELS[c] for c in codes if c in LABELS))
    if any(c not in LABELS for c in codes):
        known.append("Есть дополнительные ограничения данных.")
    return known[:5]


def confidence(s):
    c = s.get("opportunity", {}).get("confidence") or {}
    n = number(c.get("score")) if c.get("basis") == "data_quality_proxy" else None
    # UX display bands only: v2, never used for strategy/validation or profit probabilities.
    return "мало данных" if n is None or n < 0.4 else "средне" if n < 0.7 else "много данных"


def reasons(s):
    if s.get("opportunity", {}).get("decision") not in ("WATCH", "STRONG_WATCH"):
        return []
    lines = human_codes(s["opportunity"].get("reasons", []))
    discount = number(s.get("ask_comparables", {}).get("discount_fraction_proxy", {}).get("value"))
    if discount is not None and discount > 0:
        lines.insert(0, "Цена ниже сопоставимых объявлений; это ещё не цена сделки.")
    if s.get("serial", {}).get("patterns"):
        lines.append("У номера есть заметный рисунок; надбавка за него не доказана.")
    if number(s.get("competition", {}).get("cheaper_comparable_count")) == 0:
        lines.append("В нашей выборке нет более дешёвых близких предложений.")
    return list(dict.fromkeys(lines))[:3] or ["Radar отметил подарок по сохранённым данным."]


def keyboard(key, url=None, links=None, source=None):
    token = key.hex if hasattr(key, "hex") else str(key).replace("-", "")
    rows = [
        [
            {"text": "🧠 Почему?", "callback_data": "why:" + token},
            {"text": "📊 Похожие", "callback_data": "comp:" + token},
        ],
        [
            {"text": "🎨 Внешний вид", "callback_data": "vis:" + token},
            {"text": "👁 Что с подарком", "callback_data": "out:" + token},
        ],
        [{"text": "🛰 Состояние", "callback_data": "stat:" + token}],
    ]
    groups: dict[tuple[str, str], list[dict]] = {}
    for i in links or []:
        if gift_url(i.get("url")):
            groups.setdefault((i["source"], i["url"]), []).append(i)
    for (market, link), items in list(groups.items())[:8]:
        name = SOURCE.get(market, market)
        asks = " / ".join(price(i.get("ask")) + " " + safe(i.get("currency")) for i in items)
        label = (
            f"{EMOJI.get(market, '🔗')} {name} · {asks}"
            if len(groups) > 1
            else f"🔗 Открыть на {name}"
        )
        rows.append([{"text": label[:64], "url": link}])
    if not groups and gift_url(url):
        rows.append([{"text": "🔗 Открыть на " + SOURCE.get(source, "площадке"), "url": url}])
    return {"inline_keyboard": rows}


def alert(s, why_now=(), test=False):
    if test:
        return (
            "🧪 TEST — НЕ СИГНАЛ\n\nЭто проверка интерфейса. Radar не рекомендует этот пример "
            "и не предлагает его покупать.\nКнопки проверяют разделы бота. "
            "Тест не учитывается в результатах."
        )
    o = s.get("opportunity", {})
    name = s.get("display_name") or "Подарок"
    title = (
        "🚨 STRONG WATCH"
        if o.get("decision") == "STRONG_WATCH"
        else "🔥 Radar нашёл интересный подарок"
    )
    lines = [
        title,
        "",
        f"{safe(name, 80)} #{safe(s.get('number'))}",
        f"{SOURCE.get(s.get('market'), 'Площадка')} · "
        f"{price(s.get('ask'))} {safe(s.get('currency'))}",
        "",
        "Почему заметил:",
        *["• " + r for r in reasons(s)],
        "",
        "Данных: " + confidence(s),
        "Ликвидность: пока изучается",
    ]
    comp = s.get("ask_comparables", {})
    reference = number(comp.get("estimate_ask_proxy", {}).get("value"))
    discount = number(comp.get("discount_fraction_proxy", {}).get("value"))
    if reference is not None and discount is not None:
        lines += [
            f"Похожие объявления: {price(reference)} {safe(s.get('currency'))}",
            f"Ниже ориентира на {price(round(discount * 100, 1))}%.",
        ]
    links = s.get("market_links", {}).get("items", [])
    if len({i["source"] for i in links}) > 1:
        lines += ["", "Где ещё есть:"]
        lines += [
            f"{SOURCE.get(i['source'], i['source'])} — {price(i['ask'])} {safe(i['currency'])}"
            for i in links[:8]
        ]
        when = local_time(s.get("market_links", {}).get("as_of"))
        if when:
            lines.append("Наблюдали " + when)
    lines += ["", "⚪ Наблюдение по объявлениям. Прибыль и срок продажи неизвестны."]
    return "\n".join(lines)[:1000]


def message(s, key, why_now=(), test=False):
    if s.get("basis") == "getgems_provider_liquidity" and not test:
        return native_message(s)
    text = alert(s, why_now, test)
    image = s.get("visual_context", {}).get("image_url")
    result = {"photo": image, "caption": text} if image and not test else {"text": text}
    result["reply_markup"] = keyboard(key, links=s.get("market_links", {}).get("items", []))
    context = s.get("market_links", {})
    canonical = gift_url(context.get("canonical_url"))
    if canonical and not any(i["source"] == "telegram" for i in context.get("items", [])):
        result["reply_markup"]["inline_keyboard"].append(
            [{"text": "✈️ Карточка подарка в Telegram", "url": canonical}]
        )
    return result


def native_message(s):
    from app.adapters.listing_links import exact_url

    flow = s.get("provider_flow") or s.get("liquidity") or {}
    hourly = flow.get("windows", {}).get("1h", flow)
    lines = [
        "💎 Getgems — "
        + (
            "активный спрос"
            if s.get("liquidity_decision") == "HOT_FLOW"
            else "кандидат для проверки"
        ),
        safe(s.get("display_name") or s.get("source_asset_id"), 80),
    ]
    for label, value in (
        ("Сообщений SOLD за час", hourly.get("sales_count")),
        (
            "Известных покупателей за час",
            hourly.get("buyers", {}).get("unique_known", hourly.get("unique_buyers")),
        ),
        (
            "Сопоставимых SOLD",
            s.get("comparables", {}).get("sample_size", flow.get("comparable_count")),
        ),
    ):
        if value is not None:
            lines.append(f"{label}: {safe(value)}")
    lines.append(f"Текущий ask: {price(s.get('ask'))} {safe(s.get('currency'))}")
    reference = number(s.get("reference_price"))
    if reference is not None:
        lines.append(f"Ориентир SOLD провайдера: {price(reference)} {safe(s.get('currency'))}")
        ask = number(s.get("ask"))
        if reference > 0 and ask is not None:
            lines.append(
                f"Отличие ask от ориентира: {price(round((ask / reference - 1) * 100, 1))}%"
            )
    when = local_time(s.get("observed_at"))
    if when:
        lines.append("Цена проверена " + when)
    lines += [
        "PAPER ONLY. SOLD — сообщения Getgems, не независимое подтверждение исполнения.",
        "Прибыль и срок продажи неизвестны.",
    ]
    buttons = []
    url = exact_url(s.get("listing_url"), "getgems", s.get("source_asset_id"))
    if url:
        lines.append("Открыть товар: " + url)
        buttons.append([{"text": "💎 Открыть на Getgems", "url": url}])
    return {"text": "\n".join(lines)[:2000], "reply_markup": {"inline_keyboard": buttons}}


def why(s):
    if s.get("opportunity", {}).get("decision") not in ("WATCH", "STRONG_WATCH"):
        return (
            "🧠 По этому сохранённому примеру Radar не выдавал сигнал.\n"
            "Покупать его бот не предлагает."
        )
    risks = human_codes(s.get("opportunity", {}).get("risks", []))
    return "\n".join(
        [
            "🧠 Почему Radar обратил внимание",
            "",
            *["• " + r for r in reasons(s)],
            "",
            "Что стоит учитывать:",
            *["• " + r for r in risks[:3]],
            "Истории пока недостаточно для уверенной оценки скорости продажи.",
        ]
    )[:2000]


def comparables(s):
    labels = {
        "A": "Та же модель и фон",
        "B": "Та же модель",
        "C": "Совпадает часть атрибутов",
        "D": "Похож по цветам",
    }
    items = [
        i
        for i in s.get("comparables", {}).get("items", [])
        if i.get("tier") in labels and i.get("price") is not None
    ][:5]
    when = local_time(s.get("knowledge_cutoff"))
    lines = ["📊 Похожие", "Данные на " + when if when else "", ""]
    for i in items:
        lines += [
            f"{price(i['price'])} {safe(i.get('currency'))} · "
            f"{SOURCE.get(i.get('source'), 'Площадка')} · {age(i.get('age_seconds'))}",
            labels[i["tier"]],
            "Цена сделки подтверждена."
            if i.get("execution_price_verified")
            else "Данные площадки; цена сделки не подтверждена.",
            "",
        ]
    if not items:
        lines.append("Точных аналогов пока недостаточно.")
    lines.append(
        "⚠️ Цена объявления или сообщение площадки не всегда означают подтверждённую цену сделки."
    )
    return "\n".join(lines)[:2500]


def visual(s):
    context = s.get("visual_context", {})
    lines = [
        "🎨 Визуально похожие подарки",
        "",
        "Radar сравнивает цвета подарков. Это пока не оценка красоты и не денежная надбавка.",
    ]
    if not context.get("features"):
        lines.append("Изображение или сравнение для этого подарка пока не готово.")
    else:
        lines.append(
            f"В сохранённой выборке найдено похожих по цветам: {len(context.get('neighbors', []))}."
        )
    return "\n".join(lines)


def outcome(o):
    if not o:
        return "👁 Новых достоверных наблюдений по этому сигналу пока нет."
    title = (
        "✅ Исполнение продажи подтверждено"
        if o.get("execution")
        else "🟢 Подарок сменил владельца"
        if o.get("transfer") or o.get("owner_changed")
        else "🟡 Обновление по сигналу"
    )
    lines = [title, ""]
    states = {
        "provider_sold_unverified": "Getgems сообщает SOLD; это не независимая проверка сделки.",
        "provider_cancelled": "Getgems сообщает о снятии с продажи.",
        "provider_repriced": "Getgems сообщает о повторном выставлении с другой ценой.",
        "provider_listed": "Getgems сообщает о выставлении на продажу.",
        "still_listed": "Подарок всё ещё выставлен на продажу.",
        "ask_changed": "Продавец изменил цену.",
        "missing_unconfirmed": (
            "Объявление перестало наблюдаться. Это ещё не подтверждение продажи."
        ),
    }
    if o.get("listing_status") in states:
        lines.append(states[o["listing_status"]])
    elif not o.get("execution"):
        lines.append("Свежих сведений об объявлении пока недостаточно.")
    if o.get("ask_after") is not None:
        lines += [
            f"Было: {price(o.get('ask_before'))} {safe(o.get('currency'))}",
            f"Наблюдали: {price(o['ask_after'])} {safe(o.get('currency'))}",
        ]
    if o.get("provider_sold"):
        lines.append("Площадка сообщает о продаже; исполнение ещё требует проверки.")
    if o.get("official_sale_report"):
        lines.append("Получены сведения о последней продаже; связь с объявлением не доказана.")
    if o.get("transfer"):
        lines.append("TONAPI подтвердил перенос NFT; сам перенос не доказывает продажу.")
    if o.get("execution_price") is not None:
        lines.append(
            f"Подтверждённая цена: {price(o['execution_price'])} "
            f"{safe(o.get('execution_currency'))}"
        )
    elif o.get("transfer") or o.get("execution"):
        lines.append("Цена сделки пока неизвестна.")
    elif not o.get("execution"):
        lines.append("Продажа пока не подтверждена.")
    when = local_time(o.get("as_of"))
    if when:
        lines.append("Данные на " + when)
    return "\n".join(lines)[:2000]


def status(state):
    core = state.get("core", {})
    health = core.get("health", {}).get("status")
    if state.get("status") != "ONLINE" or health != "ok":
        lines = [
            "🔴 Radar временно недоступен",
            "",
            "Бот работает, но сейчас не может получить состояние основной системы. "
            "Новые сигналы появятся после восстановления связи.",
        ]
        when = local_time(state.get("refreshed_at"))
        if when:
            lines.append("Последнее обновление статуса: " + when)
        return "\n".join(lines)
    flip = core.get("flip", {}).get("status")
    tonapi = core.get("tonapi", {}).get("status")
    lines = [
        "🛰 Gift Radar",
        "",
        "🟢 Radar работает",
        "🟢 Анализ подарков работает"
        if flip == "PAPER_RESEARCH_RUNNING"
        else "🟡 Состояние анализа временно не подтверждено",
        "🟢 TONAPI работает в режиме проверки"
        if tonapi in ("SHADOW_RUNNING", "RUNNING")
        else "🟡 Состояние TONAPI временно не подтверждено",
        "",
        "Сегодня (с 03:00 МСК):",
    ]
    for key, label in (
        ("decisions_today", "Решений сохранено"),
        ("watch_today", "WATCH"),
        ("strong_today", "STRONG WATCH"),
        ("sent_today", "Сигналов отправлено"),
    ):
        if state.get(key) is not None:
            lines.append(f"{label}: {safe(state[key])}")
    completed = core.get("learning", {}).get("last_completed") or {}
    if completed.get("trained") is not None:
        lines += [
            "",
            f"Обучено моделей: {completed['trained']}",
            f"Прошли проверку: {safe(completed.get('validated'))}",
        ]
    lines += ["", "⚪ Реальная торговля отключена."]
    return "\n".join(lines)


def performance(p):
    if not p or p.get("alerts") is None:
        return "📈 Результаты Radar\n\nСводка временно недоступна."
    lines = ["📈 Результаты Radar", "", f"Сигналов отправлено: {p['alerts']}"]
    if not p["alerts"]:
        lines += ["Подходящих WATCH пока не было.", "Тестовые сообщения сюда не входят."]
    else:
        lines += [
            f"Завершившихся окон наблюдения: {p.get('matured', 0)}",
            f"Окон ещё ожидается: {p.get('pending', 0)}",
            f"Исход пока неизвестен в окнах: {p.get('censored', 0)}",
            f"Переносов NFT после сигнала: {p.get('transfers', 0)}",
            f"Подтверждённых исполнений: {p.get('executions', 0)}",
        ]
        if not p.get("verified_execution_prices"):
            lines.append("Данных о подтверждённой цене сделки недостаточно.")
    lines += ["", "Изменение цены объявления — не заработок. Достоверный PnL пока не рассчитан."]
    return "\n".join(lines)


def debug(data):
    return "Техническая диагностика\n" + safe(
        json.dumps(data, ensure_ascii=False, default=str), 3600
    )
