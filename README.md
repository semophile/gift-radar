# GIFT RADAR — аналитика Telegram Collectible Gifts

Система сбора истории и read-only аналитики коллекционных подарков Telegram: MTProto, маркетплейсы Portals / Tonnel / Getgems, PostgreSQL, сигналы и paper-trading, дашборд в Mini App.

- **Стек:** Python, FastAPI, SQLAlchemy, Alembic, PostgreSQL, Docker; Mini App на React + TypeScript + Vite

> Код опубликован для портфолио. Токены ботов, `.env`, базы данных, служебные файлы деплоя и сборки в репозиторий не входят.

> Адреса серверов в документации и скриптах заменены на `VPS*_HOST`.

---

# GIFT RADAR

Личная система сбора истории и read-only analytics Telegram Collectible Gifts.
PHASE 0–5: MTProto, Portals/Tonnel, PostgreSQL, ask analytics, paper/backtest и calibration research.
Verified live scopes — [PHASE 2](docs/phase2.md), analytics/API — [PHASE 3](docs/phase3.md).
Итоговый live smoke PHASE 2 и команды для native PostgreSQL —
[локальные credentials и smoke test](docs/phase2-live-smoke.md).
Analytics возвращает ask proxies; PHASE 4 реализует signals и hypothetical paper
fills. Реальная торговля, кошелёк, transfers и уведомления отсутствуют.
Единственный допустимый режим — `APP_MODE=paper`.

## Запуск Docker

Требуются Docker Desktop с Linux engine и Docker Compose v2.24+.
Команды выполняются из корня проекта:

```powershell
Copy-Item .env.example .env
docker compose up -d --build
docker compose ps -a
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/health/db
Invoke-RestMethod http://localhost:8000/health/redis
Invoke-RestMethod http://localhost:8000/health/collectors
```

Копируйте `.env.example` только при отсутствии собственного `.env`.
Compose запускает PostgreSQL 17, Redis 7, одноразовый migration service, затем
FastAPI под непривилегированным пользователем. Для `migrate` нормален `Exited (0)`.
API доступен только на loopback: [health](http://localhost:8000/health),
[OpenAPI](http://localhost:8000/docs). Backend не содержит frontend.

Без credentials Telegram — `disabled`; это ожидаемое состояние, не получение
реальных рыночных данных. Запуски collector записываются даже в этом состоянии.
`/health` проверяет процесс; готовность БД/Redis проверяется отдельными endpoints.
Redis пока проверяется как инфраструктура, не используется как источник истины.
Portals и Tonnel по умолчанию также `disabled`. Для каждого источника работает
собственная coroutine и собственный cooldown; health показывает все три источника.

```powershell
docker compose logs --tail 50 api migrate
docker compose exec -T postgres psql -U gift -d gift_radar -c "SELECT source,status,records_seen,records_created,records_updated FROM collector_runs ORDER BY started_at DESC LIMIT 5;"
docker compose stop
```

Данные остаются в named volumes. Примерные локальные credentials в Compose —
только для разработки. При изменении пароля существующего PostgreSQL volume
одной правки `.env` недостаточно: пароль роли меняется отдельно.

## Локальная разработка

Python 3.12+ и [uv](https://docs.astral.sh/uv/). Контейнер использует Python 3.12;
локальная проверка также возможна на Python 3.13.

```powershell
uv sync --frozen
docker compose up -d postgres redis
uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8001
```

Локальный API использует порт 8001, чтобы не конфликтовать с Compose API на 8000.
Запускайте только один collector для одной session/source. При параллельной
разработке оставьте `TELEGRAM_ENABLED=false` в одном из процессов.

## Настройка Telegram

Все переменные перечислены в `.env.example`, типы и ограничения — в
`app/config.py`. Нужны собственные `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` и
существующая авторизованная `TELEGRAM_SESSION_STRING`, совместимая с Kurigram.
Приложение не вызывает интерактивный login, не запрашивает SMS и не создаёт
session-файлы. Отсутствующая конфигурация даёт `disabled`, недоступная/истёкшая
авторизация — `unavailable`/ошибку текущего прохода, без остановки API.

Установите `TELEGRAM_ENABLED=true` и JSON-массив официальных базовых gift IDs
в `TELEGRAM_COLLECTION_IDS`. Пустой массив означает только чтение каталога.
Ни display name, ни номер конкретного collectible не заменяют base gift ID.
После изменения env пересоздайте API: `docker compose up -d --force-recreate api`.

Один проход сохраняет каталог, наблюдения каждого listing и снимки выбранных
коллекций. Интервал по умолчанию 300 секунд, запросы последовательные с паузой.
FLOOD_WAIT соблюдается, retries и страницы ограничены. Большой FLOOD_WAIT
ставит transport в cooldown; scheduler PHASE 5 сохраняет оставшийся срок в PostgreSQL.

## Проверки

```powershell
uv run ruff check app tests migrations
uv run mypy app --follow-imports=silent
uv run pytest -q -m "not integration"
```

Интеграционные тесты требуют настоящего PostgreSQL и отдельной тестовой базы.
Впервые создайте её и примените миграции:

```powershell
docker compose up -d postgres redis
docker compose exec -T postgres createdb -U gift gift_radar_test
$env:TEST_DATABASE_URL='postgresql+asyncpg://gift:gift_local_only@localhost:54329/gift_radar_test'
$env:DATABASE_URL=$env:TEST_DATABASE_URL
uv run alembic upgrade head
Remove-Item Env:DATABASE_URL
uv run pytest -q
uv run alembic check
```

Повторно `createdb` не нужен. Tests очищают только базу с суффиксом `_test`;
никогда не направляйте их на рабочую историю. Без `TEST_DATABASE_URL`
integration tests пропускаются — это не считается полным проходом проверки.
Unit fixtures синтетические; `tests/fixtures/live/` содержит очищенные реальные
listings responses с явным provenance. Telegram session и реальная торговля
в fixtures не сохраняются.

## Архитектура и файлы

```text
app/
  config.py                 валидируемая конфигурация и SecretStr
  domain.py                 canonical identity, attributes, observations
  adapters/base.py          MarketAdapter и capability flags
  adapters/telegram.py      allowlist MTProto чтения, normalization, pagination
  adapters/http.py          bounded read-only HTTPS transport
  adapters/portals.py        экспериментальный scoped listings adapter
  adapters/tonnel.py         экспериментальный scoped listings adapter
  adapters/marketplace.py    Decimal/identity/attribute normalization
  models.py                 схема PostgreSQL
  repository.py             история, dedup, identity reconciliation, as-of reads
  collector.py              durable collector_runs и ingestion
  scheduler.py              independent polling и PostgreSQL source locks
  analytics/                as-of ask metrics, history, GET API, DB smoke
  main.py                   FastAPI lifespan, health и analytics router
migrations/versions/        frozen schema + append-only protection
tests/                      fixtures, unit и PostgreSQL integration tests
docs/                       research, architecture, database, analytics,
                            collectors, security, roadmap, verification
docker/Dockerfile
docker-compose.yml
pyproject.toml
uv.lock
AGENTS.md
```

Разделение: transport → canonical models → transactional repository → PostgreSQL.
Analytics читает историю через as-of boundary и не знает marketplace API.
Read-only adapter не предоставляет buy/list/offer execution methods.

Выбор зависимостей: FastAPI/Pydantic v2 — API и строгие контракты;
SQLAlchemy 2 async/asyncpg/Alembic — транзакции, ограничения и миграции;
Kurigram 2.2.26 — актуальный проверенный raw MTProto layer;
Redis — подготовленная инфраструктура cache; structlog — безопасные JSON logs;
httpx — общий HTTP/testing guard; curl-cffi 0.16.3 — совместимый read-only
Tonnel transport. asyncio достаточно для текущего scheduler.
NumPy/pandas/SciPy и ML будут добавлены вместе с вычислительными модулями,
а не как неиспользуемые зависимости PHASE 1. Версии зафиксированы в `uv.lock`.

## Ограничения и следующий этап

PHASE 2 закрыта для verified scopes 2026-10-11. Authenticated Telegram подтвердил
две Portals коллекции и Lucky Locket Tonnel. Последний simultaneous проход записал
40 Portals observations, 18 Tonnel и 80 Telegram quotes (40 gifts × TON/XTR).
В native PostgreSQL накоплены 74/19/140 listings и 80/36/160 snapshots соответственно.
Tonnel работает через bounded curl-cffi transport и minimal verified filter.
Его прежний отказ не остановил Portals/Telegram: реальная изоляция доказана.
11 sanitized captures; [SQL/evidence и FINAL STATUS](docs/phase2-live-smoke.md).
Tests: 737 passed, 1 Redis test deselected; Ruff/Mypy PASS (22 source files).
Portals price unit GRAM сверена с exact API row и official native TON coin rename;
FX нет. Его token validity нельзя проверить публичным listings route.
Getgems поддерживает ordinary read-only ReadApi: verified listings, provider history, offers, attributes and statistics. Включение требует GETGEMS_ENABLED=true и verified mappings; подробности — docs/phase5-7-getgems.md. Fragment остаётся отдельным research observer; MRKT и GiftAsset не подключены.
Текущие listings не являются sales tape. `missing_unconfirmed` не означает
продажу. Пагинация не атомарна; неполные снимки не закрывают listings.
TON и Stars разделены; FX и USD не выдумываются. Атрибутная редкость без
численной вероятности не превращается в процент. Marketplace owner metadata
пока не собирается. Foundation tables не подтверждают sales/offers/ML ingestion;
PHASE 3–4 engines реализованы отдельно с ограничениями наблюдаемой ask истории.

Проверены access modes и две страницы каждого рынка, измерен ingestion lag.
Tonnel listing timestamps/feed latency и numeric rate window остаются unknown.
Неподтверждённые sales/offers — capabilities=false; fees/FX неизвестны.
HTTP snapshots partial, исчезновение не закрывает listing. PHASE 3 реализована
как read-only ask analytics; sales-based valuation не заявляется.

## PHASE 3: native API и аналитика

Существующий .env и работающий native PostgreSQL используются без Docker.
Один bounded live cycle нового scheduler добавил 137 snapshots; накоплено 413.
[Evidence, ограничения и проверки](docs/phase3.md).

```powershell
uv run python -m app.analytics.smoke
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

API запускает read-only polling с интервалом COLLECT_INTERVAL_SECONDS, default 300s
после цикла. Для API без фонового сбора: `$env:COLLECTORS_ENABLED='false'` перед стартом.
Credentials остаются в ignored .env. Не перезаписывайте настроенный .env примером.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/current?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/compare?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/history?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/analytics/opportunities?collection_id=5872744075014177223'
```

GET /analytics/listings даёт public gift/listing UUID для filters/comparables.
Все маршруты поддерживают aware as_of. Stale>900s исключается из цен; gap/малый
sample → unavailable. Confidence — versioned quality proxy, не вероятность прибыли.
Полные query/read models и формулы — [analytics.md](docs/analytics.md).
Без TEST_DATABASE_URL PostgreSQL tests skipped; отсутствующий Redis skips только
его отдельный health test. PHASE 3 сохранила schema; PHASE 4 добавляет revision
41f42026a0401 для simulation artifacts и nullable unknown paper fees.

Повторный bounded Tonnel collector с SQL проверкой:
`uv run python -m app.adapters.tonnel_smoke`. Постоянный scheduler PHASE 5 запущен,
его состояние доступно через `/research/collector-status`.
Текущая native PostgreSQL база работает; Docker Desktop для этой команды не нужен.

## PHASE 4: signals и paper/backtest

[Контракт, формулы, fill modes и реальные ограничения](docs/phase4.md).
Новых dependencies нет; миграция нужна только для immutable artifacts и NULL fees.

```powershell
uv run alembic upgrade head
uv run python -m app.simulation.run --collection-id 5872744075014177223 --start 2026-10-11T14:07:40Z --end 2026-10-11T16:07:40.266485Z --mode observed-only
uv run python -m app.simulation.smoke
```

Runner читает только сохранённую историю и добавляет только simulation records.
Повтор того же result идемпотентен. API самостоятельно paper runs не запускает.
`--mode optimistic|conservative|observed-only|confirmed-evidence-only`, `--step-seconds 300`,
`--minimum-score 5`, optional `--output result.json`.
Необязательные `--hypothetical-fee-bps` и `--hypothetical-flat-fee` явно задают
отдельный fee scenario; gross ask PnL сохраняется отдельно, real net profit unknown.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/signals/current?collection_id=5872744075014177223'
Invoke-RestMethod 'http://127.0.0.1:8000/signals?run_id=RESULT_UUID'
Invoke-RestMethod 'http://127.0.0.1:8000/signals/SIGNAL_UUID'
Invoke-RestMethod 'http://127.0.0.1:8000/paper/positions?run_id=RESULT_UUID'
Invoke-RestMethod 'http://127.0.0.1:8000/paper/trades?run_id=RESULT_UUID'
Invoke-RestMethod 'http://127.0.0.1:8000/backtest/results?run_id=RESULT_UUID'
```

UUID берётся из CLI/result output. Stored routes фильтруют одновременно
recorded_at и end по aware `as_of`; past query не видит поздно записанный final
state. `/signals/current` считает ephemeral snapshot signals без записей;
его detail требует тот же collection_id/as_of. Pagination offset/limit<=200.
`SIMULATION_READ_MAX_RUNS=10`, больший запрос -> 503, выбирайте run_id;
`SIMULATION_MAX_ARTIFACT_BYTES=2000000`, oversized result не сохраняется.

Real-data smoke: 413 snapshots, 2 verified collections × 3 fill modes,
0 simulated entries/exits, source history digests неизменны, source requests=0.
Sparse/partial history и низкий score не были заменены выдуманными fills.
[Evidence](docs/evidence/phase4-paper-backtest-smoke.json).
Полные checks: [PHASE 4 validation](docs/evidence/phase4-final-validation.json).
Это исторический smoke PHASE 4; его evidence не изменено. Реальный execution отсутствует.

## PHASE 5: накопление данных и calibration research

[Контракт, verified scopes, rejection funnel и ограничения](docs/phase5.md).
Scheduler сейчас непрерывно работает на native PostgreSQL, API — loopback 8000.
Docker Desktop не требуется. Автозапуск установлен для текущего пользователя
Windows при входе; для сбора компьютер должен работать и не находиться в sleep.

```powershell
uv run alembic upgrade head
# Идемпотентное включение supervisor и автозапуска текущего пользователя:
& .\scripts\enable-collection.ps1
Invoke-RestMethod 'http://127.0.0.1:8000/research/collector-status'
Invoke-RestMethod 'http://127.0.0.1:8000/research/discovery-status'
Invoke-RestMethod 'http://127.0.0.1:8000/research/dataset-growth'
Invoke-RestMethod 'http://127.0.0.1:8000/research/dashboard'
# Остановка только проектных процессов и удаление проектного logon shortcut:
& .\scripts\stop-collection.ps1
```

Supervisor использует `.venv`, ignored `.env` и существующую `.local-runtime/pg`
на 127.0.0.1:54339; не создаёт и не очищает БД. PostgreSQL остаётся запущенным
после stop. Ни credentials, ни sessions не передаются через process arguments.
При следующем enable отсутствующий native PostgreSQL запускается из прежнего
data directory. Обновления schema применяются отдельной командой до запуска.

`COLLECT_INTERVAL_SECONDS=300` задаёт паузу после завершённого source run,
`COLLECTOR_HEARTBEAT_SECONDS=15` — heartbeat. Supervisor включает
`COLLECTORS_ENABLED`, `USE_VERIFIED_DB_SCOPES`, `DISCOVERY_ENABLED` в своём процессе.
Discovery по умолчанию выполняется не чаще раза в сутки, исследует до пяти
страниц и добавляет до четырёх scopes каждого marketplace за проход.
Все новые mappings требуют двух независимых официальных Telegram gift checks.
`DISCOVERY_INTERVAL_SECONDS`, `DISCOVERY_PAGES`, `DISCOVERY_MAX_NEW_SCOPES`
конфигурируются в `.env`. PHASE 5 не меняет credentials или стратегию автоматически.

Research запускается явно по сохранённой истории, без запросов к marketplaces:

```powershell
uv run python -m app.research.run --collection-id 5895603153683874485 --start 2026-10-11T18:15:00Z --split 2026-10-11T18:45:00Z --end 2026-10-11T19:15:00Z --step-seconds 300
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports'
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports/REPORT_UUID/rejection-funnel'
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports/REPORT_UUID/threshold-sweep'
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports/REPORT_UUID/walk-forward'
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports/REPORT_UUID/paper-performance'
Invoke-RestMethod 'http://127.0.0.1:8000/research/reports/REPORT_UUID/sufficiency'
```

Вместо REPORT_UUID используйте ID из CLI или `/research/reports`.
Aware `as_of` ограничивает доступ одновременно по historical end и recorded_at.
GET не запускает sweep, не создаёт orders и не применяет параметры.
OFAT sweep сравнивает baseline и двенадцать исследовательских вариантов только
на calibration period; validation получает один заранее замороженный вариант.
При недостаточной calibration history параметры не выбираются, validation
проверяет исходный baseline. Результат текущих реальных окон —
`INSUFFICIENT_HISTORY`, 0 baseline paper fills; net profit/sales/FX unknown.

Planning targets — минимум две отдельные недели истории и 1000 observations
на коллекцию/валюту в каждом периоде, плюс coverage/quality/outcome критерии.
Календарное время не гарантирует появление fills. Дополнительные лимиты вычислений,
sampling grid и смысл счётчиков описаны в PHASE 5; oversized research отклоняется
явно, без скрытого sampling. Отчёты immutable и идемпотентны.
PHASE 5 не добавляет real execution.

## Автоматическое обучение

[Обучающий контур, quality gates, API и запуск](docs/learning.md).
Отдельный learning service на loopback 8001 установлен в Windows Startup.
Он каждый час записывает forecasts ask proxies на 1/6/24 часа, после созревания
проверяет их по as-of данным и раз в шесть часов переобучает CatBoost quantile model.
Short history = INSUFFICIENT_HISTORY; experimental/validated models работают
только в shadow, без реальных сделок и без автоматической смены trading thresholds.
Existing collector на 8000 продолжает работать независимо; `.env` не изменён.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8001/learning/status'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/dashboard'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/metrics'
& .\scripts\disable-learning.ps1  # отключает только обучение
```

Sales/realized profit/fees/FX остаются unknown. Накопление 2–3 недель — план
для первой серьёзной проверки, не обещание качества модели или заработка.

## PHASE 5.5: official transaction truth

[Evidence, lifecycle, watcher и ограничения](docs/phase5-5-transaction-truth.md).
Официальные value/last-sale observations хранятся отдельно от listings. Первый
исторический last-sale claim не является новой продажей. Watcher использует тот же
Telegram adapter/session; лимит 20 дополнительных RPC в час включает identity и
value requests, retries и restart. Исходная история append-only.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/sales/status'
Invoke-RestMethod 'http://127.0.0.1:8000/sales/recent'
Invoke-RestMethod 'http://127.0.0.1:8000/sales/lifecycles?collection_id=5895603153683874485&currency=TON'
Invoke-RestMethod 'http://127.0.0.1:8000/sales/liquidity?collection_id=5895603153683874485&currency=TON'
Invoke-RestMethod 'http://127.0.0.1:8000/sales/executable-value?collection_id=5895603153683874485&currency=TON'
Invoke-RestMethod 'http://127.0.0.1:8000/sales/model-status?collection_id=5895603153683874485&currency=TON'
# Explicit DB-only shadow research, with the existing unrelaxed gates:
.venv\Scripts\python.exe -m app.sales.run --collection-id 5895603153683874485 --output docs/evidence/sale-shadow-run.json
```

Optional aware `as_of` применяется к observation и ingestion clocks. GET ничего не
обучает и не записывает. Shadow research CLI сохраняет отдельный immutable report;
повтор с тем же as-of/content безопасен, другой результат требует нового имени файла.
Он не включает automatic training и не заменяет ask-learning. На текущих данных
результат `INSUFFICIENT_HISTORY`; источник не даёт полного trade tape или доказанной
непрерывной доступности для negative labels. Просто ждать три дня недостаточно.

`confirmed-evidence-only` — fail-closed simulation: asks сами по себе не исполняют
paper orders. Native fixed-price receipt и buyability contracts пока не подтверждены;
production fills в этом режиме отсутствуют. RUB provider quotes не переводятся в TON.
Неподтверждённый PnL остаётся MARK_TO_MODEL/UNREALIZED; real execution выключен.

[Локальное окно сбора и отчёт 72 часов](docs/accumulation-72h.md).

Подробности: [research](docs/research.md), [architecture](docs/architecture.md),
[database](docs/database.md), [analytics](docs/analytics.md),
[collectors](docs/collectors.md), [security](docs/security.md),
[roadmap](docs/roadmap.md), [результаты проверок](docs/verification.md).
