# Проверка PHASE 0–5

Последняя проверка — PHASE 5: **860 passed, 1 skipped** (Redis health),
1 upstream Kurigram warning; Ruff PASS, Mypy PASS (46 source files).
[Контракт](phase5.md), [validation](evidence/phase5-final-validation.json),
[live accumulation/restart smoke](evidence/phase5-accumulation-smoke.json).
Результаты PHASE 0–4 ниже сохранены как архив.

## Архив: PHASE 2 закрыта, 2026-10-11

- **737 passed, 1 deselected**, 1 upstream Kurigram DeprecationWarning:
  uv run pytest -q -k 'not test_fastapi_lifespan_health_and_redis'.
  Использована отдельная native gift_radar_test. Все PostgreSQL integration tests
  прошли; исключён только Redis lifespan test. Redis/Docker PASS не заявляется.
- uv run ruff check app tests migrations: PASS.
- uv run mypy app --follow-imports=silent: PASS, 22 source files.
- 18 tests нового Tonnel curl transport проверяют точную allowlist, safe session
  options, отсутствие cookies/redirects, decoded size bound, cancellation,
  timeout/error redaction, Decimal и общий 429 cooldown.
- Настоящий Tonnel HTTP 200, две страницы по 10, 20 разных source IDs, repeat 10/10
  через 1.689885 s; 18 обычных listings сохранены, две premarket rows исключены.
  [HTTP и PostgreSQL proof](evidence/phase2-tonnel-collector-20261011T150904481187Z.json).
- Причины несовместимости устранены по фактическим controls: httpx 403,
  curl-cffi 200 для public query; former extended filter 400, minimal scoped filter 200.
  Общая серверная причина 403 и конкретный дополнительный filter не установлены.
- Последний simultaneous проход: Portals 40 observations, Tonnel 18, Telegram 80
  валютных observations. В рабочей базе накоплены 74/19/140 listings соответственно,
  80/36/160 snapshots. [SQL proof](evidence/phase2-final-collectors.json).
  Только read-only SQL исправлен после report column ambiguity; collectors
  ради отчёта не повторялись. HTTP metadata этого прохода не сохранились.
- Все snapshots partial; sales/offers 0 и capabilities=false. Seller values,
  negative ingest lags, unverified gifts 0. Cross-source live gift overlap не
  наблюдался; reconciliation подтверждён PostgreSQL tests.
- Реальная изоляция Tonnel access_denied от успешных Portals/Telegram commits:
  [previous scan](evidence/phase2-collectors-20261011T142336463936Z.json).
- Official authenticated Telegram catalogue 151 collections; четыре unique-gift
  mapping checks подтверждают два Portals scopes и один Tonnel Lucky Locket scope.
  [Evidence](evidence/phase2-mappings-20261011T023057915347Z.json).
  17 mapping tests проверяют conflicts и исключение owner data. Native source IDs
  не выдаются за Telegram unique IDs; configured Tonnel route не native collection ID.
- Исправлен Kurigram Session.invoke(retries=0), который не отправлял RPC; regression
  tests используют реальный установленный Session.invoke с mocked send.
- Portals public UI 14.99 GRAM совпал с price exact API row. TON.org и official
  native rename announcement подтверждают тот же coin без FX. Currency evidence
  сохранено в новых 40 Portals snapshots.
  [Evidence](evidence/phase2-portals-public-price-unit.json).
- Auth access modes проверены: Portals actual/absent/invalid дают listings 200;
  Tonnel saved auth и anonymous дают list 200, invalid control — non-listing response.
  Валидность Portals token/TTL/private permissions не заявляется.
- Последняя run: Portals listing age 12.856159–248.421031 s; ingestion lag
  Portals 0.172183–1.126153 s, Tonnel 0.190990–0.904173 s.
  Tonnel message_post_time отсутствует, export_at не listing time; feed latency
  и numeric quota неизвестны. Portals numeric rate headers сохранены, окно unknown.
- 11 настоящих sanitized captures: 5 Portals, 6 Tonnel; секреты/session/PII не
  сохранены. Browser captures и native HTTP captures имеют разный provenance.
- .env ignored/untracked; APP_MODE=paper; все три источника enabled в verified scopes.
  Постоянный scheduler не запущен. Native PostgreSQL loopback 54339, migration head
  5f72026a0201; Docker/volumes/служба 5432 не менялись. Schema не менялась.

Выходной критерий bounded read-only foundation выполнен. Неподтверждённые
timestamps/feed SLA/fees/rate window/sales/offers остаются ограничениями данных.
PHASE 3 не начата. Полный [FINAL STATUS](phase2-live-smoke.md).

Финальный privacy audit: 11 fixtures и 11 evidence JSON проверены; 67 Portals
rows и 60 Tonnel rows повторно прошли sanitizer. Совпадений с локальными credential
values и запрещённых персональных fields — 0.
[Машиночитаемый результат проверки](evidence/phase2-final-validation.json).

## Архив: адаптеры PHASE 2, 2026-09-24

Добавлены read-only Portals/Tonnel, общий HTTP transport, source scopes/mappings,
provenance/quality и независимые collector tasks. Новая revision: `5f72026a0201`.

- **119 passed, 1 deselected**, 1 upstream Kurigram DeprecationWarning.
  Выполнено на настоящем PostgreSQL 17.11, Python 3.13.5.
- Исключён только `test_fastapi_lifespan_health_and_redis`, которому нужен
  работающий Redis. Это не полный green Docker/Redis прогон новой версии.
- Ruff проходит; mypy проходит для 15 source files.
- Миграции от пустой БД до head выполнены в изолированном native PostgreSQL
  `gift_radar_test`, loopback 54339. `alembic check`: расхождений нет.
- `docker compose config --quiet` проходит. Обновлённый Compose stack не запускался:
  Docker Desktop аварийно завершался на служебном `sailor-ingest.sock`.
- FastAPI 0.2.0 отдельно запущен Uvicorn на 127.0.0.1:8001 с тестовой БД:
  `/health`, `/health/db`, `/health/collectors` возвращали 200; все три источника
  были disabled и записали collector_runs. Недоступный Redis вернул ожидаемый 503.
  Временный API и private PostgreSQL после проверки остановлены.
- Рабочие Docker volumes не менялись; новая миграция к рабочей Docker-БД пока
  не применена. После восстановления движка `docker compose up -d --build`
  выполнит её через migration service.

Для проверки использован уже установленный PostgreSQL, без изменения существующей
службы/данных. Временный cluster создан в `.local-runtime/pg`, исключённом из Git
и Docker context. Команда тестов:

```powershell
$env:TEST_DATABASE_URL='postgresql+asyncpg://gift@127.0.0.1:54339/gift_radar_test'
uv run pytest -q -k 'not test_fastapi_lifespan_health_and_redis'
```

Новые проверки: HTTP allowlist/redirects/body size/JSON/Decimal, timeout и 429
cooldown; обе marketplace fixtures и pagination; wrong currency/scope/bundle/
premarket; idempotent collection aliases, отказ при remap; объединение raw IDs
двух рынков через проверенную пару collection+number; сохранение provenance и
quality; полный mocked HTTP → collector → PostgreSQL; health всех трёх sources.

Авторизованного marketplace smoke test не было. Проверенные анонимные probes:
Tonnel HTTP 403, Portals network error без HTTP status. Sales/offers/fees не
подтверждены; capabilities остаются false. Полные ограничения — [phase2.md](phase2.md).

Штатные команды Docker shutdown/restart не восстановили engine. Попытка
принудительной остановки Docker и удаления служебного socket была отклонена
автоматической проверкой (`blocked by policy`); операция не выполнялась.

## Архив: проверка PHASE 0–1

Дата: 2026-09-24. Проверки выполнены в этом workspace, а не только описаны.

## Результат

- `docker compose up -d --build` — успешно. PostgreSQL 17 и Redis 7 healthy;
  FastAPI container healthy, migration service завершился с кодом 0.
- Контейнер: Python 3.12.14. Локальные тесты: Python 3.13.5.
- Alembic: `29d132ae8f01 (head)`. Обе миграции применены к рабочей и отдельной
  тестовой БД. `alembic check`: новых schema operations нет.
- Полный `pytest -q` с заданным `TEST_DATABASE_URL`: **40 passed**, 0 skipped,
  1 upstream DeprecationWarning от Kurigram/pyrogram utils на Python 3.13.
- `ruff check app tests migrations`: успешно.
- `mypy app --follow-imports=silent`: успешно, 11 source files.
- HTTP `/health`, `/health/db`, `/health/redis`: 200, `status=ok`.
- `/health/collectors`: Telegram `disabled`; завершённый collector_run сохранён
  в рабочем PostgreSQL. Credentials не предоставлены.

## Что покрыто

Реальный PostgreSQL: schema/migrations, replay и дубликаты, изменения цены
112 → 109 → 102, исчезновение без создания sale, неполный scan, два markets
для одного canonical gift, out-of-order observations, позднее обнаружение
identity после complete scan, конфликтующий replay, observed/ingested as-of,
запрет UPDATE/DELETE истории, collector metrics/errors и восстановление
следующим проходом. FastAPI lifespan и Redis проверены интеграционно.

Synthetic raw Kurigram fixtures: TON nanounits, Stars+nanos, identity, rarity,
malformed response, timeout, bounded retry, FLOOD_WAIT и cooldown следующего
цикла, repeated cursor/page cap/count mismatch, disabled/unauthorized state,
запрет RPC вне allowlist. Конфигурация отвергает live mode, canonical schema
отвергает naive timestamps, отрицательные/NaN prices и неподтверждённый XTR FX.

В ходе проверки исправлены несовпадающие статусы adapter/collector, локальный
Redis IPv6 timeout (`127.0.0.1` вместо localhost), и возврат старого listing в
активное состояние при позднем поступлении истории.

## Пределы проверки

Ни один авторизованный запрос к Telegram market не выполнялся. Это не
подтверждение live coverage, server-side schema compatibility, производительности
на большом каталоге или положительного trading edge. Portals/Tonnel/прочие
marketplaces не подключены. Buy/sell/offer/list/transfer/wallet execution нет.

Fee calculation, fair value, paper execution и backtest strategy tests относятся
к будущим фазам: соответствующих engines сейчас нет. Production backup/restore,
TLS, нагрузочные проверки, CVE audit и отдельные DB roles не проводились.

Тестовая база `gift_radar_test` содержит синтетические fixtures; рабочая
`gift_radar` не заполнялась ими. Контейнеры оставлены запущенными на loopback.
## PHASE 4 — итоговая проверка 2026-10-11

838 passed, 1 skipped (Redis health), upstream Kurigram warning; Ruff/Mypy PASS
(39 source files). 52 новых PHASE 4 cases проверяют 100000 TON outlier, future
leakage/as-of, identity conflicts, stale/partial data, три fill modes, fees,
детерминированность и zero source-history mutations. PostgreSQL integration
выполнена в native gift_radar_test, 17 PHASE 4 cases; migration 41f42026a0401
применена также к рабочей БД. Alembic check не нашёл schema drift.

Реальный stored-data smoke: 413 listing snapshots/1239 attribute observations,
две verified collections, шесть simulation runs. 0 entries/exits; отсутствующие
outcomes не подменены. API 200, digests 13 source tables до/после совпадают,
source requests/write marketplace/wallet operations=0. Privacy audit новых
fixtures/artifacts PASS. Docker reset/volume deletion не выполнялись.

[Контракт PHASE 4](phase4.md), [smoke evidence](evidence/phase4-paper-backtest-smoke.json),
[final validation](evidence/phase4-final-validation.json).

## PHASE 5 — итоговая проверка 2026-10-11

22 новых cases, из них 13 на native PostgreSQL gift_radar_test. Проверены
chronological split/frozen selection без validation leakage, детерминированность,
OFAT sensitivity, missing agreement, insufficiency и bounded capacity; immutable
reports/as-of/API/privacy/zero source mutations; durable interval/cooldown,
owner fencing, source isolation, orphan recovery и stopped health.
Миграция 72552026a0501 применена к working/test; Alembic check PASS.

Live discovery: 151 Telegram collections в каталоге, verified scan scopes
6 Telegram / 6 Portals / 5 Tonnel. В рабочей БД 8045 snapshots на
2026-10-11T19:42:43.693803Z; source/currency/collection counts есть в smoke.
Native supervisor/worker восстановление подтверждено; logon shortcut установлен,
reboot Windows не проводился. Исторические 413/1239/21 rows имеют прежние digests,
duplicate listing+observed keys=0. PostgreSQL/Docker data не очищались.

Четыре real research reports по двум коллекциям дают INSUFFICIENT_HISTORY,
0 baseline intents/fills/exits. Lower-score research scenarios не получили
подтверждение availability; параметры не выбирались и не применялись.
Реальная доходность не заявляется. Public fixtures/evidence и четыре PostgreSQL
artifacts прошли credential/personal-field audit; .env ignored/untracked.
Непрерывный read-only collector оставлен работать; PHASE 6 не начата.

