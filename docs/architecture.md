# Архитектура

Python 3.12+ modular monolith: FastAPI lifecycle запускает независимые asyncio
collectors Telegram, Portals и Tonnel; PostgreSQL хранит историю и защищает polling
source locks. PHASE 3 analytics читает canonical snapshots через GET API. Redis
проверяется отдельным health endpoint, не участвует в analytics/scheduler.
Live integration подтверждена в bounded verified scopes; [PHASE 2](phase2-live-smoke.md).
Celery, frontend и execution отсутствуют.

## Границы модулей

- `app/config.py`: Pydantic Settings, env, SecretStr, только режим paper.
- `app/domain.py`: immutable canonical models, Decimal, aware timestamps, отдельные TON/XTR и источник identity.
- `app/adapters/base.py`: MarketAdapter и capability flags; неподдерживаемый метод выбрасывает UnsupportedCapability, а не возвращает пустые «данные».
- `app/adapters/telegram.py`: Kurigram transport, read-only allowlist, pagination, normalization, retry. Только здесь находятся Telegram TL types.
- `app/adapters/http.py`, `portals.py`, `tonnel.py`, `marketplace.py`: HTTPS allowlist, bounded reads, source contracts, operator-verified scopes и normalization. HTTP batches не заявляют полную coverage.
- `app/collector.py`: run lifecycle, транзакции по коллекциям, безопасные error codes.
- `app/scheduler.py`: независимый polling с PostgreSQL advisory lock на каждый source.
- `app/repository.py`: PostgreSQL upserts справочников, append snapshots, identity reconciliation, depth metrics и as-of чтение.
- `app/models.py`, `app/db.py`, `migrations/`: SQLAlchemy schema, session factory, Alembic.
- `app/analytics/`: immutable facts/read models, Decimal ask proxies, history, GET API и DB smoke.
- `app/simulation/`: quality signals, heuristic ranks, chronological paper fills/backtest, GET read models и явный local runner; без transport.
- `app/main.py`: FastAPI factory, lifecycle, health и подключение analytics router.

Поток: source → adapter → ListingBatch → transaction → immutable snapshots + mutable listings projection. Ошибка источника записывается в collector_runs/system_events; следующий цикл продолжает работу. Каждому источнику соответствует отдельная task, collection scope и transport cooldown; ошибка одного не отменяет остальных. Общий список source scopes выбирается через Settings.collection_ids/source mappings. Подробности — [phase2.md](phase2.md).

## Гарантии и ограничения

История append-oriented: repository добавляет observations, migration `29d132ae8f01`
запрещает row-level UPDATE/DELETE history triggers. Mutable projections и завершение
run обновляются отдельно. Триггеры не заменяют роли и не блокируют TRUNCATE/DDL.
Global ingestion lock сериализует запись. Отдельные source locks PHASE 3 защищают
poll cycle от дублирования. Для Telegram session рекомендуется один worker;
HA session manager не реализован. COLLECTORS_ENABLED=false отключает polling.

Миграции выполняются отдельно до старта, не автоматически в lifespan. `/health` означает liveness; `/health/db` проверяет доступ к alembic_version, `/health/redis` — PING; `/health/collectors` — последнюю run и staleness. Наличие health=ok не доказывает полноту данных, правильную последнюю revision или live Telegram integration.

Сохранение коллекций транзакционное по batch; run может содержать уже успешно записанные коллекции и позднее failed. Нет обещания общей транзакции всего рынка. observed_at/ingested_at отделяют момент наблюдения от доступности данных; as-of не использует будущие поступления. Details: [database.md](database.md), [collectors.md](collectors.md).

Analytics repository не читает private seller/profile fields и mutable latest
projections для исторической цены. API фиксирует repeatable-read/read-only
transaction; расчетные threads не блокируют collectors. Все цены имеют currency,
cutoff и quality metadata; sales/offers/fees/FX остаются unavailable.
[Контракт PHASE 3](analytics.md), [результаты проверки](phase3.md).

Security boundary — [security.md](security.md); источники — [research.md](research.md).
Analytics не импортирует marketplace-specific types и не вызывает transport.

PHASE 4 добавляет simulation поверх того же as-of Dataset. GET API не запускает
симуляцию; explicit CLI append-ит только paper records и immutable artifact.
Artifact отделяет historical end от recorded_at, final state не появляется
в более ранних reads. Hypothetical fees/haircut отдельно от gross asks.
Подробные гарантии, modes и реальные ограничения — [phase4.md](phase4.md).

PHASE 5 добавляет `app/research/`: canonical historical diagnostics, predeclared
OFAT sweep и frozen chronological holdout. Transport остаётся в adapters;
`adapters/discovery.py` проверяет два разных официальных gifts до записи alias.
Scheduler reload-ит только verified DB aliases и сохраняет due/cooldown/heartbeat.
Windows supervisor обеспечивает локальный restart и current-user logon startup;
HA/always-on host не заявляется. Research пишет только immutable artifacts;
GET/dashboard не меняют source history и стратегию. [PHASE 5](phase5.md).

`app/learning/` добавляет самостоятельный DB-only service на loopback 8001:
causal features → immutable forecast → matured as-of feedback → chronological
quantile training → versioned shadow model. Существующий API/collectors на 8000
не перезапускаются и не дублируются. Learning не импортирует adapters и не меняет
strategy thresholds. Отдельные locks, supervisor и Startup shortcut; детали —
[learning.md](learning.md).
