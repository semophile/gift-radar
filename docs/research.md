# Исследование источников GIFT RADAR

Дополнение 2026-10-11: после локального Telegram login выполнены authenticated
GetStarGifts/GetUniqueStarGift/GetResaleStarGifts, verified mappings и реальная
запись всех трёх источников в PostgreSQL. Tonnel direct access подтверждён через
curl-cffi 0.16.3 и minimal scoped filter; PHASE 2 закрыта для verified scopes.
Review зависимости и currency evidence — [phase2-research.md](phase2-research.md);
[live итог](phase2-live-smoke.md).
Утверждения об отсутствии live credentials/fixtures ниже относятся к архивному
статическому аудиту 2026-09-24.

Проверено 24 сентября 2026: открыты официальные страницы Telegram, GitHub REST API (metadata/commits/tree), исходные файлы и PyPI metadata. Это ограниченный статический аудит, не penetration test и не подтверждение работоспособности авторизованных API. Непроверенный сторонний код не запускался. Даты ниже — committer date последнего commit default branch, не дата релиза. Внешние ответы могут измениться.

## Решение PHASE 1

Основной источник — официальный Telegram MTProto через **Kurigram**, изолированный transport с собственным read-only adapter. PyPI на дату проверки: **2.2.26**. Импортируется как `pyrogram`; оригинальный Pyrogram одновременно устанавливать нельзя. Причина выбора — активный upstream, обновляемая TL schema и async API. Альтернатива Telethon также поддерживается: архив GitHub не означает прекращения проекта, upstream перенесён в Codeberg. Ни одна из этих библиотек не является официальной библиотекой Telegram.

Не подключаем marketplace wrappers как runtime dependencies. Их read/write возможности смешаны, контракты не гарантированы. Portals/Tonnel — отдельный PHASE 2 после проверки контрактов и доступа. GiftAsset — дополнительный источник с самостоятельной provenance, не замена первичным наблюдениям.

## Официальный Telegram API

Открытые страницы сейчас отображают layer 225. Kurigram dev schema уже содержит layer 229; это расхождение важно: версия публичной страницы, dev-ветки и установленного пакета не обязаны совпадать. Release schema проверяется отдельно при установке, а не выводится из dev-ветки.

- [payments.getStarGifts](https://core.telegram.org/method/payments.getStarGifts): `hash:int`; каталог базовых gifts, ответ может быть NotModified. Доступен users и bots. Это не перечень всех unique items и не продажи.
- [payments.getResaleStarGifts](https://core.telegram.org/method/payments.getResaleStarGifts): обязательны `gift_id`, `offset`, `limit`; поддерживает сортировку, фильтры атрибутов, attributes_hash, for_craft, stars_only. Только users. `sort_by_price` и `sort_by_num` взаимоисключающие; без них сортировка по последнему изменению resale price. `next_offset` — непрозрачный cursor. Возвращает текущие листинги; пагинация не является атомарным снимком рынка.
- [payments.getUniqueStarGift](https://core.telegram.org/method/payments.getUniqueStarGift): чтение по `slug`, только users; неверный slug даёт STARGIFT_SLUG_INVALID. Уникальные `id`, `gift_id` базовой коллекции и `num` имеют разную семантику.
- [payments.getUniqueStarGiftValueInfo](https://core.telegram.org/method/payments.getUniqueStarGiftValueInfo): только users, `slug`; оценка, валюта, initial sale, необязательная last sale, floor/average/listed count. Это не полный trade tape. Provider estimate нельзя выдавать за собственный fair value, last sale нельзя повторно считать новой продажей при каждом опросе.
- [payments.sendStarGiftOffer](https://core.telegram.org/method/payments.sendStarGiftOffer): изменяющий состояние метод; peer, slug, StarsAmount, duration, random_id, optional paid-message Stars. Может создавать денежное обязательство. В PHASE 1 запрещён.
- [payments.updateStarGiftPrice](https://core.telegram.org/method/payments.updateStarGiftPrice): изменяет resale price через InputSavedStarGift и StarsAmount. Только users. В PHASE 1 запрещён.
- [inputInvoiceStarGiftResale](https://core.telegram.org/constructor/inputInvoiceStarGiftResale): **TL constructor, не RPC-метод**. Поля slug, to_id, optional ton. Часть purchase flow; не нужен коллектору и запрещён в PHASE 1.

В `starGiftUnique.resell_amount` используется **Vector<StarsAmount>**, не scalar: могут присутствовать Stars и TON. `starsTonAmount.amount` выражен в nanotons (1 TON = 10^9); Stars не конвертируются в TON фиксированным выдуманным курсом. Missing цена/FX — отсутствие значения, а не ноль. Источник: [Telegram gifts](https://core.telegram.org/api/gifts), [Kurigram TL schema](https://github.com/KurimuzonAkuma/pyrogram/blob/aab954ef3583a776ef8a830976e09fcbdcc52f5a/compiler/api/source/main_api.tl).

Полный публичный глобальный журнал исполненных сделок этими семью API не подтверждён. Исчезновение листинга означает только отсутствие в завершённом наблюдении: продажа, снятие, передача или ограничение видимости не различимы без подтверждения. Неполный/ошибочный проход не должен массово закрывать листинги. `observed_at` и source event time нужно хранить отдельно.

Фиксированного гарантированного requests/sec на этих страницах нет. Обрабатывать [FLOOD_WAIT и RPC errors](https://core.telegram.org/api/errors): соблюдать указанное ожидание, ограничивать concurrency, не обходить лимиты ротацией аккаунтов. Bot token не заменяет user session для resale. Встроенный session key имеет широкие полномочия; read-only обеспечивается нашим кодом, не ограниченным токеном Telegram.

## Аудит кандидатов

### Kurigram

[Upstream](https://github.com/KurimuzonAkuma/pyrogram), [commit 2026-09-22 17:18:43 UTC](https://github.com/KurimuzonAkuma/pyrogram/commit/aab954ef3583a776ef8a830976e09fcbdcc52f5a), LGPL-3.0. [PyPI metadata](https://pypi.org/pypi/kurigram/json): pyaes>=1.2.0, python-socks[asyncio]>=2.4.0; optional tgcrypto/uvloop/qrcode. Проверены структура, compiler schema и package metadata, не весь криптографический код. Authentication: API_ID/API_HASH и авторизованная пользовательская session. Преимущество — typed generated raw layer; риск — быстрые schema updates и полный доступ библиотеки к session. Pin release, тестировать raw normalization fixtures и поддерживать dependency review. Telegram FLOOD_WAIT, собственного гарантированного лимита нет. Более официальный путь — TDLib, но native build и другой API усложняют Python MVP; прямой MTProto остаётся официальным протоколом.

### bleach-hub/portalsmp

[Commit 2025-08-07](https://github.com/bleach-hub/portalsmp/commit/77fb2177d70019a2e52bf32ff4b613c2228703f2); **архивирован**, MIT. PyPI dependencies: kurigram>=2.2.6, curl_cffi>=0.10.0. [portalsapi.py](https://github.com/bleach-hub/portalsmp/blob/77fb2177d70019a2e52bf32ff4b613c2228703f2/portalsmp/portalsapi.py) использует RequestAppWebView для authData и reverse-engineered `portals-market.com/api/`. Authorization `tma ...` нужен запросам. Общий изменяемый HEADERS может смешивать credentials между запросами; просмотренные GET вызовы не задают явный timeout. Sync HTTP блокирует event loop. Есть purchase/offer/withdraw функций — лишняя поверхность риска. README предположение о TTL токена не контракт. Rate limit/SLA не подтверждены; API может сломаться без version notice. Официальный Telegram покрывает собственный resale, но не гарантирует покрытие Portals. Не выбран.

### bleach-hub/tonnelmp

[Commit 2025-07-06](https://github.com/bleach-hub/tonnelmp/commit/68064f70919931a5730948bb06549be15c131486); не архивирован, MIT. [setup.py](https://github.com/bleach-hub/tonnelmp/blob/68064f70919931a5730948bb06549be15c131486/setup.py): curl_cffi>=0.5.7, pycryptodome>=3.19.1. [marketapi.py](https://github.com/bleach-hub/tonnelmp/blob/68064f70919931a5730948bb06549be15c131486/tonnelmp/marketapi.py) также импортирует fake_useragent, отсутствующий в этом dependency list. Часть public чтения допускает пустой authData, private операции требуют Telegram initData. Browser impersonation, разные hostnames (включая gifts.coffin.meme для write), mutable HEADERS и write API требуют отдельного review. Есть timeout=10 и проверки 403/429, но это не SLA и не гарантия правильного backoff. Документированный в wrapper page size 30 не является requests/sec. Официальный стабильный контракт не подтверждён. Не выбран.

### ssamy2/TelegramGifts

[Commit 2026-07-29](https://github.com/ssamy2/TelegramGifts/commit/a1a8aeb2db94cecb422f3a12ca210e4ab08226dc), MIT, не архивирован. [pyproject](https://github.com/ssamy2/TelegramGifts/blob/a1a8aeb2db94cecb422f3a12ca210e4ab08226dc/pyproject.toml): requests. Не требует Telegram credentials. Проверены client/cache/identity и наличие cache tests: [cache.py](https://github.com/ssamy2/TelegramGifts/blob/a1a8aeb2db94cecb422f3a12ca210e4ab08226dc/TelegramGifts/cache.py) по умолчанию создаёт git checkout отдельного assets repository, обновляет кеш, вызывает subprocess для git. Хорош как metadata cache, но mutable external assets и GitHub availability не дают подтверждённых execution timestamps/полноты истории. GitHub limits и частота кеша не marketplace SLA. Более первичный источник metadata — getUniqueStarGift. Не используется для цен и продаж.

### GIFT-ASSET/giftasset_mcp

[Commit 2026-03-20](https://github.com/GIFT-ASSET/giftasset_mcp/commit/97489e5c795718ac90b7d35d422fd749955ec525); GitHub license=null, явная лицензия не установлена — не копировать код. Dependencies mcp[cli]>=1.0.0, httpx>=0.27.0, pydantic>=2.0.0. [client.py](https://github.com/GIFT-ASSET/giftasset_mcp/blob/97489e5c795718ac90b7d35d422fd749955ec525/src/client.py): GIFTASSET_API_KEY в x-api-token, base `api.giftasset.dev`, configurable env URL; httpx async timeout 30s. Риски: ошибочный configurable host может получить token, логируются тексты ошибок, generic Exception стирает типы, `_truncate_list` намеренно отбрасывает данные. Для LLM context допустимо, для history collector — нет. Numeric rate limits/SLA не установлены. Предпочтительнее самостоятельный HTTP adapter к provider API после согласования доступа.

### GIFT-ASSET/gift_asset_api

[Commit 2026-04-12](https://github.com/GIFT-ASSET/gift_asset_api/commit/8f54c821708c70d3081c5da413ea103d03320173); GitHub license=null, явная лицензия не установлена. Это преимущественно docs/SDK guidance/workshops, не воспроизводимый backend агрегатора. [DOCS.md](https://github.com/GIFT-ASSET/gift_asset_api/blob/8f54c821708c70d3081c5da413ea103d03320173/DOCS.md) ссылается на giftasset.gifts/docs, примеры содержат giftasset.pro: расхождение с MCP api.giftasset.dev нужно разрешить до передачи credentials. API key, 401 описаны; зависимости самого backend, freshness guarantees, dedup semantics и численные rate limits неизвестны. Утверждение README о live sales не проверялось реальными credentials. Официальный API поставщика более прямой путь, чем его MCP wrapper; Telegram остаётся источником первичных identities.

## Современные альтернативы

- **Telethon 1.45.0**: [официальная установка](https://docs.telethon.dev/en/stable/basic/installation.html) указывает Codeberg, [commit 2026-09-21](https://codeberg.org/Lonami/Telethon/commit/7e0bf14a7cf85c08e8394407090eabba7d8d3151). MIT; pyaes/RSA, optional cryptg, API credentials+session; общий риск full-account access и Telegram FLOOD_WAIT. Поддерживаемая резервная MTProto библиотека. Старый GitHub архив не основание считать её заброшенной. Не добавляем вторую библиотеку без необходимости.
- **Colonel-Courtz/tg-gifts-sdk**: [commit 2026-05-16](https://github.com/Colonel-Courtz/tg-gifts-sdk/commit/120f775e9b3e593d29290c3903362a2d2424a276), один commit; pyproject заявляет Apache-2.0, GitHub metadata NOASSERTION. Dependencies httpx/curl_cffi/tenacity. Async, retry и offline fixtures лучше соответствуют архитектуре, но README честно называет bounty MVP, Portals/Fragment endpoint configuration требует подтверждения. InitData/header authentication, browser impersonation; публичного SLA/лимита нет. Статус alpha, не доказанное production replacement.
- **Getgems provider API**: [OpenAPI](https://api.getgems.io/public-api/docs.json) прочитан напрямую. Есть ReadApi; GiftApi требует выдаваемого по запросу доступа, FragmentApi — partner access. Поэтому не приписываем anonymous доступ ко всем gifts. Это предпочтительнее scraping, но подключение требует отдельной проверки key scope, тарифного лимита и coverage. Wallet operations не нужны.
- **Fragment/MRKT**: стабильный общедоступный контракт для нужной полноты истории не подтверждён в этом аудите. Не создаём фиктивный работающий collector. Public NFT metadata/media не равны sales API.

## Что пока не доказано

Release-проверка: установлен Kurigram 2.2.26 из lockfile; нормализация тестируется
на его реальных raw TL constructors, включая `StarsTonAmount`, `StarsAmount` и
объектную `StarGiftAttributeRarity`. Это проверка установленного Python-контракта,
не авторизованного server-side ответа. Итоги — [verification.md](verification.md).

Live Telegram ответы без credentials не проверены; все нормализационные fixtures синтетические. Авторизация на marketplace, TTL tokens, реальные provider rate limits, полнота sales, отсутствие wash trades и delayed reporting неизвестны. Следующий этап — разрешённый read-only integration smoke test, raw schema contract fixtures с удалёнными персональными данными, наблюдение rate limits и quality dashboard. Наличие красивого floor или агрегаторской оценки само по себе не является trading edge.
