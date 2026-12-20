# Коллекторы

Реализованы Telegram MTProto adapter и экспериментальные read-only Portals/Tonnel adapters. Все выключены без необходимой конфигурации. Getgems, Fragment, MRKT и GiftAsset не подключены. Ни один marketplace write method не входит в adapter interface. Настройка mappings и HTTP contracts — [phase2.md](phase2.md), результаты исследования — [phase2-research.md](phase2-research.md).

Tonnel использует curl-cffi 0.16.3 с Chrome TLS/HTTP profile внутри общего
ReadOnlyHTTP guard. Только exact HTTPS POST /api/pageGifts; cookies, redirects,
env proxies и внутренние curl retries отключены. Minimal verified filter:
price/buyer/asset/gift_name, price_range=null. Premarket/loan/auction/bundle rows
отбрасываются normalizer. Две real pages и PostgreSQL ingestion подтверждены
2026-10-11; snapshots остаются partial.

## Запуск и доступ

Settings: telegram_enabled, API_ID/API_HASH, SESSION_STRING и telegram_collection_ids. Все credentials должны присутствовать, иначе healthcheck возвращает disabled без login prompt. Session передаётся Kurigram in-memory; updates отключены, session file не создаётся. Недействительная/недоступная session возвращает unavailable. Authenticated live reads и collector ingestion проверены 2026-10-11; результаты — [live smoke](phase2-live-smoke.md).

FastAPI lifespan запускает три независимых цикла сразу; далее sleep collect_interval_seconds после завершения каждой run. collect_once сохраняет run до network work, вызывает healthcheck/catalogue, проходит только явно заданные source collection IDs. Пустой список Telegram IDs означает только catalog collection; пустые HTTP scopes отключают соответствующий collector. Shutdown отменяет все tasks, закрывает adapters, Redis и DB engine.

## Telegram contract

Используются GetStarGifts(hash=0), GetResaleStarGifts(gift_id, offset, limit); доступны get_gift и get_value_info по slug, но scheduler их не вызывает и value info не пишет в sales. `_call` допускает только эти четыре exact raw types. Capabilities sales_history/offers/buy/listing/attribute_filters остаются false: наличие official API filter не означает, что adapter его уже экспонирует.

Страницы читаются по opaque next_offset. Complete требует конца cursor, неизменного неотрицательного count между страницами, отсутствия повторных gift IDs и совпадения количества уникальных gifts с count. Repeated cursor, max_pages, изменение count, повторный gift, count mismatch, malformed response или mid-scan failure означают incomplete. Повторный listing across pages дедуплицируется, сохраняется первое увиденное значение в проходе. Даже согласованный scan не атомарен: изменения рынка между страницами могут остаться незамеченными. Malformed ответ не может стать complete empty snapshot. При частично накопленных данных сохраняется batch с complete=false. Ошибка до первых записей может завершить run failed.

Raw collectible scope проверяется по collection ID. Из атрибутов нормализуются model, pattern→symbol и backdrop; остальные types пропускаются. На валюту формируется отдельное observation. TON raw_price — nanotons, price/price_ton = raw/10^9. XTR raw/price — Stars с nanos; price_ton=NULL. price_usd, seller и listed_at Telegram adapter пока не заполняет. Неизвестная currency/duplicate currency отклоняет обработку; не выполняется fallback на TON.

## Ошибки и метрики

Pinned Kurigram 2.2.26 считает `Session.invoke(retries)` количеством внутренних
попыток: 0 не отправляет RPC. Adapter передаёт `retries=1, retry_delay=0`;
ограниченные внешние retries выполняет `_call`. Regression tests проверяют
это через установленный Session.invoke с mocked send.

Запросы сериализованы asyncio.Lock, interval и timeout конфигурируются. Timeout/OSError получают bounded exponential retry. FLOOD_WAIT записывает monotonic `_retry_after`: короткий wait соблюдается в текущем вызове, длинный завершает его как unavailable; последующие циклы не вызывают Telegram до конца cooldown. PHASE 5 scheduler сохраняет оставшийся срок в PostgreSQL перед завершением source cycle и читает expiry после restart. Hard crash до commit ещё может потерять не записанный expiry; HA session coordinator не реализован. Ротация аккаунтов для обхода лимитов отсутствует.

Statuses: running, success, partial, disabled, unavailable, failed, cancelled. Error logs хранят exception class, не message/payload. Persistence failure логируется отдельно, цикл продолжает работу. Последняя run доступна через `/health/collectors`; при недоступной DB endpoint возвращает 503. `/health` — liveness, не collector readiness.

Для следующего source реализовать canonical normalization, explicit capabilities, source-specific retry/auth state, fixtures на реальные очищенные contracts, pagination coverage и подтверждённый sales event ID. Incomplete observation не подтверждает delisting; `missing_unconfirmed` не превращать в sale. Auth renewal/read APIs не должны неявно запускать writes. Подробности: [research.md](research.md), [security.md](security.md).

PHASE 5: постоянный Windows supervisor, verified DB scopes, fenced per-source
heartbeat и durable interval. Daily bounded discovery проверяет новые routes
двумя официальными Telegram gifts; catalogue names сами не создают mappings.
Состояние и рост истории доступны через `/research/collector-status`,
`/research/discovery-status`, `/research/dataset-growth`.
[Scope/config/restart evidence](phase5.md).
