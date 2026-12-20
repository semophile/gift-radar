# PHASE 2: итоговый read-only live smoke, 2026-10-11

**PHASE 2 закрыта для проверенных scopes Portals/Tonnel. PHASE 3 не начата.**
Реальные adapters получили данные по сети и записали их в native PostgreSQL.
Fixtures в collectors не подавались. Полнота рынка не заявляется.

## PHASE 2 FINAL STATUS

```text
Portals live auth: PASS (public read access; token validation NOT PROVEN)
Tonnel live auth: PASS (saved auth accepted; anonymous listings read also confirmed)
Real listings: PASS (both actual collectors → PostgreSQL)
Real mappings: PASS (2 Portals scopes, 1 Tonnel scope; official Telegram evidence)
Pagination: PASS (both sources, 2 bounded pages; completeness NOT PROVEN)
Freshness measured: YES (observation intervals, ingestion lag; Portals listing age)
Sales history confirmed: NO
Offers confirmed: NO
Sanitized live fixtures: YES (5 Portals, 6 Tonnel)
Tests: 737 passed, 1 deselected (Redis lifespan), 1 upstream warning
Ruff: PASS
Mypy: PASS (22 source files, --follow-imports=silent)
Remaining blockers: none for the bounded PHASE 2 exit criterion.
Data limits: Tonnel listing timestamps/feed latency and numeric rate window unknown;
  Portals token validity cannot be checked by this public route; sales/offers disabled.
```

Auth PASS означает проверенный **режим доступа к listings endpoint**, не private
API permissions, TTL или read-only права самого credential. У Portals actual,
absent и invalid auth дали listings HTTP 200. У Tonnel сохранённый auth дал список,
пустой auth — HTTP 200 со списком, invalid control — HTTP 200 с non-listing response.
HTTP status сам по себе не доказывает успешный read.
[Контроли доступа и цены](evidence/phase2-auth-and-price-controls.json).

## Исправления Tonnel

Прежний httpx запрос с параметрами browser query дал 403.
Тот же read query через curl-cffi 0.16.3 с Chrome TLS/HTTP profile дал 200.
Причина серверного 403 не установлена, совместимость нового клиента доказана.
Прежний расширенный scoped filter через новый transport получил 400;
минимальный price/buyer/asset/gift_name filter с price_range=null — 200.
Какой отдельный дополнительный filter вызвал 400, не установлено.

[403 control](evidence/phase2-tonnel-probe-20261011T144559679694Z.json),
[200 transport probe](evidence/phase2-tonnel-curl-probe-20261011T145837433233Z.json),
[400 filter control](evidence/phase2-tonnel-filter-control-20261011T150858206850Z.json).

Transport изолирован в app/adapters/tonnel_transport.py. ReadOnlyHTTP сохраняет
allowlist, timeout, decoded response size, bounded retries и cooldown.
Redirects, env proxies, cookies и внутренние curl retries отключены; TLS verify включён.
Marketplace SDK с торговыми методами не установлен. Normalizer продолжает
исключать premarket/bundle/loan/auction и другие special rows.

## Настоящие collectors и PostgreSQL

Workspace PostgreSQL 17.11: 127.0.0.1:54339, рабочая база gift_radar;
migration head 5f72026a0201. Schema не менялась. Tests используют gift_radar_test.
Docker/volumes и существующая служба на 5432 не менялись.

Последний **одновременный** проход трёх настоящих collectors: 2026-10-11 15:22 UTC,
page_size=10, max_pages=2, max_retries=0.
[Финальный SQL отчёт](evidence/phase2-final-collectors.json).

| Источник | Наблюдений последней run | Всего listings / snapshots | Цены последней run |
|---|---:|---:|---|
| Portals | 40 | 74 / 80 | 4.04–165.55 native TON/GRAM |
| Tonnel | 18 | 19 / 36 | 17–135 TON |
| Telegram | 80 | 140 / 160 | 40 TON: 6.48–1250; 40 XTR: 625–120603 |

80 Telegram наблюдений — 40 gifts с двумя отдельными валютными quotes.
Decimal prices сохранены точно; FX/USD/XTR conversion нет.
Накопленный count listings не равен текущему числу исполнимых предложений.

Все scans partial/complete=false. Tonnel исключил две из 20 raw rows как premarket.
Coarse code malformed_records объединяет schema rejection и unsupported scope;
это не доказательство malformed JSON у этих двух rows. Последняя run сохранила
18 обычных listings, предыдущая — тоже 18. Исчезновение listing не создаёт sale.

Source IDs, aliases и verified collection+serial сохранены. Seller values,
отрицательных ingestion lags и unverified gifts — 0. Sales/offers — 0,
supports_sales_history=false и supports_offers=false. В этих scans нет одного gift
из двух источников (multi_source_gifts=0); reconciliation проверен PostgreSQL tests.

Первый SQL отчёт имел ambiguous column. Исправлена только read-only проверка
committed данных; collectors ради отчёта не повторялись. HTTP metadata этого
simultaneous прохода не сохранились; отдельный Tonnel smoke ниже содержит HTTP 200,
Date, elapsed и реальные страницы.

Реальная изоляция ошибки подтверждена предыдущим simultaneous scan:
Tonnel access_denied не отменил Portals/Telegram commits.
[Доказательство изоляции](evidence/phase2-collectors-20261011T142336463936Z.json).
Integration tests дополнительно проверяют delay/error другого источника.

## Telegram ↔ marketplace identity

Authenticated GetStarGifts вернул 151 базовую коллекцию. Четыре GetUniqueStarGift
checks сверили base ID, slug, serial, title и все три model/backdrop/symbol.
Owners, OriginalDetails и media payloads отброшены.
[Mapping evidence](evidence/phase2-mappings-20261011T023057915347Z.json).

| Scope | Telegram base gift ID | Source collection route |
|---|---|---|
| Portals Fresh Socks | 5895603153683874485 | 5dcccebc-1977-47db-8e3e-6f92bb83c15d |
| Portals Lucky Locket | 5872744075014177223 | 2d691bb8-b064-4a54-97df-86cc9bd12672 |
| Tonnel Lucky Locket | 5872744075014177223 | telegram-base:5872744075014177223 |

Последний route — configured key, **не provider-native collection ID**.
Tonnel IDs 10487159/10487863 и serials 15184/8236 проверены по official gifts.
Prefix LuckyLocket получен из verified official slug, не из display name.
Portals tg_id в проверенных rows содержит явный slug; UUID/serial не Telegram unique ID.
Прочие коллекции не объявляются verified.

Исправлен live bug Kurigram 2.2.26: Session.invoke(retries=0) не отправлял RPC.
Теперь retries=1, retry_delay=0; внешние retries ограничивает наш transport.
Regression tests используют установленный Session.invoke с mocked send.

## Pagination, цены, timestamps и freshness

Portals: две scoped страницы по 10, 20 разных UUID; repeat page 1 через 2.604 s
сохранил 10/10. Global duplicate подтвердил неатомарность offset выдачи.
Tonnel: две страницы по 10 raw rows, 20 разных IDs; repeat page 1 через 1.689885 s
сохранил 10/10. [HTTP timings и SQL](evidence/phase2-tonnel-collector-20261011T150904481187Z.json).
Это bounded pagination PASS; полнота рынка не доказана.

Последняя run: Portals listing age 12.856159–248.421031 s.
Локальный ingested_at-observed_at: Portals 0.172183–1.126153 s,
Tonnel 0.190990–0.904173 s, Telegram TON 0.328010–1.533432 s,
Telegram XTR 0.304354–1.520245 s. Это ingestion lag и возраст listing,
**не измеренная latency provider feed**.

Tonnel message_post_time отсутствует в проверенных rows. Future export_at не
listing time; can_transfer_since — отдельное время transfer availability.
listed_at Tonnel/Telegram остаётся NULL. Tonnel server Date отличается от local
receive time примерно на 10 s и также не принимается за listing timestamp.

Portals rows не указывают currency. Публичная карточка Ice Cream #197257 показала
**14.99 GRAM**, exact API UUID 2f7f5677-346b-4116-9d86-5aed13350e0d — price=14.99.
[Browser price-unit evidence](evidence/phase2-portals-public-price-unit.json),
[публичный screenshot](evidence/phase2-portals-public-price-unit.png).
Официальные [TON.org](https://www.ton.org/) и
[объявление native coin rename](https://t.me/s/gram) подтверждают ту же native coin
под новым названием GRAM, с неизменными balances. Canonical TON — существующий
ключ этого актива, это не FX. Новые 40 Portals snapshots содержат ссылку на evidence.
Tonnel API явно возвращает asset=TON.

Portals numeric rate headers: limit=10, remaining=9, reset=0; окно неизвестно,
это не доказательство 10 requests/sec. Tonnel даёт Date, numeric rate headers
в успешных captures отсутствуют. 429 не провоцировался. Offline tests подтверждают
429/Retry-After/cooldown handling; provider quota остаётся unknown. Fees unknown.

## Fixtures, конфигурация и повторяемые команды

Сохранено **11 sanitized captures** в tests/fixtures/live: 5 Portals, 6 Tonnel.
Tonnel: два browser handoff, public native probe, две collector pages и repeat.
Portals: четыре предыдущих HTTP captures и API row для UI price match.
Исторические observed_at/mapping_verified не переписаны задним числом.
Токены/cookies/initData/session/profile/owner data удалены whitelist sanitizer.
Nested buyer/auction/premarket заменены boolean presence; дробная rarity сохранена
точно без округления. Остальные browser collection labels не verified.

Credentials/session уже настроены в ignored/untracked .env. APP_MODE=paper;
Telegram, Portals и Tonnel enabled с verified scopes. Постоянный scheduler
сейчас не запущен. Повторно входить или копировать auth не нужно.

```powershell
uv run python -m app.adapters.tonnel_smoke
uv run python -m app.adapters.mapping_smoke
uv run python -m app.adapters.live_smoke --source-collection-id 5dcccebc-1977-47db-8e3e-6f92bb83c15d
```

Первая команда запускает bounded actual Tonnel collector и SQL проверку;
вторая — official mapping check; третья — Portals pagination probe.
Они сохраняют sanitized evidence/fixtures. Auth через CLI args не передаётся.

```powershell
$env:TEST_DATABASE_URL='postgresql+asyncpg://gift@127.0.0.1:54339/gift_radar_test'
uv run pytest -q -k 'not test_fastapi_lifespan_health_and_redis'
uv run ruff check app tests migrations
uv run mypy app --follow-imports=silent
```

737 passed, 1 deselected, один upstream Kurigram warning. Все PostgreSQL tests прошли.
Исключён единственный Redis lifespan test; Redis/Docker PASS не заявляется.

Финальный audit проверил 11 fixtures и 11 evidence JSON: 67 Portals rows и
60 Tonnel rows повторно прошли sanitizer; credential matches и запрещённых
персональных fields — 0. [Validation evidence](evidence/phase2-final-validation.json).
