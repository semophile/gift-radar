# PHASE 3 — read-only analytics

Слой `app/analytics/` реализован поверх существующей истории без schema change.
Транспорт, verified mappings и read endpoints PHASE 2 сохранены. Формулы,
confidence, временной контракт и GET read models — [analytics.md](analytics.md).

## Реальный smoke

Один bounded цикл нового scheduler проверен на native PostgreSQL с существующими
локальными credentials/scopes. Telegram записал 80 observations, Portals 40,
Tonnel 17. Все runs partial, как требует контракт; неподдерживаемые Tonnel rows
не включены в ordinary asks. История выросла с 276 до **413 listing snapshots**.
Sales/offers/signals/paper_orders остались 0.
[Scheduler evidence](evidence/phase3-scheduler-smoke.json).
Постоянный процесс после smoke не оставлен.

Все analytics endpoints проверены на настоящей рабочей БД через ASGI. Read-only
transaction и counts до/после подтверждают отсутствие mutations. Outputs всех
endpoints, XTR отдельно и current as_of сохранены в
[analytics evidence](evidence/phase3-analytics-smoke.json). Public models не содержат
seller/profile/auth. Missing Tonnel scope Fresh Socks не становится нулевой ценой;
spread явно отмечает разные gifts; малая история возвращает unavailable volatility.

Последний historical cutoff: **2026-10-11T16:07:40.266485Z**. Observed combined
floor Lucky Locket = 17 TON, Fresh Socks = 4.15 TON. Это минимумы свежего
verified поднабора, не полного рынка. Текущий smoke вскоре после сбора также
получил эти цены; без продолжающегося polling они станут stale после TTL.

## Scheduler

FastAPI lifespan запускает отдельную task на каждый source. Interval default 300s
после завершения цикла, задаётся COLLECT_INTERVAL_SECONDS. PostgreSQL transaction
advisory lock отдельная для каждого source; второй process пропускает занятый
collector. Cancellation/connection close освобождает lock. Ошибка одного source
не отменяет другие; цикл пробует снова. История append-oriented, partial scan
не закрывает отсутствующие listings. Redis/Celery для этого не требуются.

COLLECTORS_ENABLED=false даёт API без marketplace clients/collection. Рекомендуется
один worker для Telegram session: lock защищает cycle, не является HA session manager.
Миграции выполняются отдельно до старта, DDL в lifespan нет.

## Запуск с существующим native PostgreSQL

```powershell
uv run python -m app.analytics.smoke
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

Первая команда читает только БД и сохраняет evidence; вторая запускает API и
read-only collectors. Для API без scheduler предварительно установите
`$env:COLLECTORS_ENABLED='false'`. Существующий .env не заменяйте примером.
Credentials не нужны в командной строке или чате. Docker для этих команд не нужен.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/current?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/compare?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/history?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/listings?collection_id=5872744075014177223&limit=10'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/opportunities?collection_id=5872744075014177223'
```

As-of query: aware ISO8601, например `&as_of=2026-10-11T15:22:16Z`.
Gift/listing UUID берётся из /analytics/listings; collection ID — Telegram base ID.

```powershell
$env:TEST_DATABASE_URL='postgresql+asyncpg://gift@127.0.0.1:54339/gift_radar_test'
uv run pytest
uv run ruff check app tests migrations
uv run mypy app --follow-imports=silent
```

При иной native конфигурации задайте собственный test URL локально. Tests очищают
только *_test; рабочая gift_radar не очищается. Без TEST_DATABASE_URL интеграционные
tests skipped, что не считается PostgreSQL PASS. Отсутствующий Redis отдельно skips
только Redis health test; lifecycle/API без Redis проверяются полностью.

## Проверки и границы

Детерминированный fixture tests/fixtures/analytics-observations.json покрывает три
источника, три цены, duplicate gift quotes, partial scans, stale, late ingestion,
future observations, tombstone, XTR, другую collection и rarity. Unit/PG tests
проверяют обе as-of границы, mapping evidence во времени, skew/spread, missing
sources, quality factors, self-exclusion/fallback, rarity unknown, history gaps/TTL,
limits/errors, GET-only API и scheduler locks/cancellation/retries.

Финальные команды: **pytest — 786 passed, 1 skipped (Redis), 1 upstream Kurigram
warning**; из них 49 новых analytics/scheduler checks, включая реальный PostgreSQL.
**Ruff PASS**, **Mypy PASS (29 source files, --follow-imports=silent)**.
Evidence/fixture audit: credentials и private fields отсутствуют, .env ignored
и untracked. [Final validation](evidence/phase3-final-validation.json).

| PHASE 3 STATUS | Результат |
|---|---|
| Analytics layer | PASS |
| Floor history | PASS — source и combined observed floors |
| Cross-market comparison | PASS — currency/identity/time guards |
| Spread analytics | PASS — signed asks, same_gift и skew |
| Comparable gifts | PASS — unique other-gift ask cohorts |
| Rarity-adjusted metrics | PARTIAL — explicit ask cohort proxy; calibrated premium unavailable |
| Confidence model | PASS — versioned uncalibrated data-quality proxy |
| Scheduler | PASS — independent read-only tasks, source locks, live bounded cycle |
| API | PASS — six GET routes, as-of, bounded outputs, safe errors |
| Tests | 786 passed, 1 skipped (Redis), 1 warning |
| Ruff / Mypy | PASS / PASS |

Observed floor не полный market floor. Comparables и rarity/attribute adjustments —
ask proxies; confidence/anomaly thresholds не calibrated. Sparse live history
пока не даёт устойчивые длинные volatility windows. Sales/offers/fees/FX и
provider feed latency unknown. История накапливается при запуске scheduler.

**Остановка после PHASE 3.** Trading, wallet, auto-buy/sell, notifications,
paper fills/backtest и ML не добавлены. API предназначен для loopback deployment.
