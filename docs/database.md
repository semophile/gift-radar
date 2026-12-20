# Модель данных

Реализация — SQLAlchemy 2 async + asyncpg + PostgreSQL. Начальная Alembic revision `6b8b336d93be`, `29d132ae8f01` добавляет append-only triggers, `5f72026a0201` — collection mappings, verified identity, provenance и quality. PostgreSQL обязателен: repository использует ON CONFLICT и advisory transaction lock, SQLite не является эквивалентной integration средой. Деньги — NUMERIC(38,9), timestamps — timezone-aware; приложение использует UTC.

## Справочники и identity

`marketplaces`, `collections` — source/collection справочники. `gifts` — внутренний UUID, canonical key, unique Telegram slug/id, collection ID и number. `gift_aliases` связывает `(source, source_gift_id)` с gift UUID. Display name никогда не primary key. Canonical key предпочитает lowercased verified Telegram slug, затем unique gift ID, затем source-scoped fallback. Telegram gift_id коллекции в raw response и ID уникального collectible различаются.

Cross-market records объединяются по подтверждённому slug/unique ID, aliases или проверенной паре collection+number (`collection_verified=true`). Последняя пара имеет partial unique index. Canonical key без slug/unique ID использует проверенную пару до source fallback. `collection_aliases` сохраняет source collection route, canonical collection и mapping evidence; переназначение существующего route отклоняется, UPDATE/DELETE запрещены. Tonnel route key задаётся оператором, поскольку native collection ID не подтверждён. Несколько кандидатов, противоречащая alias или collection/number приводят к ошибке, а не silent merge. Автоматическое сложное слияние двух уже существующих fallback identities не реализовано.

`gift_attributes` хранит наблюдения model/backdrop/symbol с source ID, name, rarity_permille и двумя временами. Unique `(gift_id, source, kind, observed_at)`. Неизвестная rarity остаётся NULL.

## Listings и история

`listings` — mutable projection, unique `(source, source_listing_id)`, gift/collection FK, currency, active, last_observed_at. Telegram source_listing_id включает валюту (`unique_id:TON` или `unique_id:XTR`): два предложения валют одного gift не смешиваются.

`listing_snapshots` — append observations: run FK, status, currency, raw_price, normalized price, nullable price_ton/USD, seller/listed_at/URL, provenance и observed/ingested timestamps. Unique `(listing_id, observed_at)` делает replay одного batch идемпотентным. Новое время с той же ценой — новое наблюдение. Старая observation сохраняется в истории без отката latest projection. Conflicting duplicate listing внутри batch отвергается; повторный timestamp с конфликтующей ценой/provenance также отклоняется после ON CONFLICT, не перезаписывает прошлое.

Полный более новый scan может создать `missing_unconfirmed` snapshot с NULL ценами и active=false. Это **не sale**. Incomplete scan не закрывает отсутствующие listings. Полный scan также не атомарен: рынок мог изменяться между страницами. Reappearance создаёт listed snapshot. Complete watermark не позволяет старому scan объявить новые записи исчезнувшими.

`collection_snapshots` хранит source/collection/run/currency/complete, JSON metrics и quality. Metrics: floor, top medians, listed_count, depth. Quality: страницы, rejected/duplicate records и безопасный error_code. Цены в JSON — decimal strings. TON и XTR вычисляются отдельно; пустой batch использует currency `NONE` и null floor, а не выдуманную валюту. Incomplete metrics описывают наблюдавшуюся выборку, не весь рынок. Portals/Tonnel snapshots всегда incomplete до проверки полноты provider contract.

`collector_runs` — started/ended/status, records_seen/created/updated, latency_ms, error_code. `created` считает новые listings; `updated` — новые snapshot records, включая missing observations, а не только изменение цены. `system_events` — безопасный тип ошибки с source и временами.

## Point-in-time чтение

`listings_as_of(T)` сначала фильтрует **observed_at <= T AND ingested_at <= T**, затем выбирает последнее observation каждого listing через row_number. Возвращает и missing tombstones: вызывающий код должен учитывать status. Нельзя читать текущий listings.active для прошлого состояния. Sales имеют дополнительный occurred_at: поздно полученная старая sale всё равно недоступна раньше observed/ingested cutoff. Коллектор не выдумывает listed_at из времени загрузки.

## Foundation tables и PHASE 4

PHASE 1 создала foundation tables. PHASE 4 явный runner заполняет `strategy_runs`,
`signals`, `paper_orders`, `paper_positions`, `paper_trades` и immutable
`simulation_artifacts`. `sales`, `offers`, `attribute_snapshots`, `market_snapshots`
и `model_predictions` не заявлены работающим ingestion/ML контрактом.

Revision `41f42026a0401` добавляет simulation artifact с collection/currency,
start/end, created_at=recorded_at и public canonical payload; UPDATE/DELETE
отклоняются. `paper_trades.fees` nullable: unknown=NULL; явные hypothetical
assumptions находятся в execution_evidence. Real fees/net profit не заявляются.
Downgrade с NULL fees отклоняется, не заменяет unknown нулём.

Append completed runs атомарен и защищён advisory lock 719304301. Row IDs scoped
strategy_run; result ID replay не добавляет дубли. Full artifact задаёт immutable
paper state/read model, legacy mutable paper_positions не используется для reads.
Требуется end<=T и recorded_at<=T. Artifact bound 2MB, read bound 10 runs по
умолчанию с explicit capacity error. [PHASE 4 контракт](phase4.md).

## PHASE 5

Revision `72552026a0501` добавляет `research_artifacts`: UUID, collection/currency,
start/split/end, recorded_at=created_at, canonical JSON payload. Append-only
trigger запрещает UPDATE/DELETE. Advisory lock 719304501 делает exact replay
идемпотентным; конфликт того же ID с другим payload отклоняется. API применяет
end<=as_of AND created_at<=as_of. Research не заполняет исходные market tables
или paper orders; paper performance хранится внутри research artifact.

`collector_states` — mutable source/owner UUID/heartbeat/state/interval/error
projection. Heartbeat update fenced owner, claim выполняется под source lock.
Due вычисляется из durable ended collector run, cooldown — из append-only
`system_events.source_cooldown` с validated UTC expiry. Recovery меняет только
orphan run status и добавляет event, committed history сохраняется.

## Автоматическое обучение

Revision `a1062026a0601` добавляет только `learning_artifacts`: model/forecast/
evaluation/worker, UUID, optional scope/currency/horizon, as_of/target_at/recorded_at,
canonical JSON и evaluation parent FK. Unique(kind,parent_id) защищает от повторной
evaluation; trigger запрещает UPDATE/DELETE, check требует recorded_at>=as_of.
Reads фильтруют обе clock границы. Forecast UUID детерминирован по time bucket
и cohort; frozen frame/evidence не переписываются при новом training run.
Model JSON хранится с SHA-256; API исключает blob. Source history не меняется.
Own locks: 719306010 worker, 719306011 derived append. [Контракт](learning.md).

Sales требует source_event_id + evidence и unique source/event, а не предположение по исчезновению listing. StrategyRun резервирует as_of/version/parameters; predictions — model_version; paper trade — fees и execution_evidence. JSON предназначен для расширяемых metrics/evidence, не для полного хранения credentials или произвольных Telegram User objects.

Migration `29d132ae8f01` устанавливает BEFORE UPDATE OR DELETE triggers на gift_attributes, listing_snapshots, sales, offers, collection/attribute/market_snapshots, paper_orders, paper_trades, signals, model_predictions, strategy_runs, system_events. Эти операции отклоняются; listings, paper_positions, collector_runs остаются mutable. Триггеры защищают от случайной row mutation, не от администратора, TRUNCATE или DROP. Production роли, партиционирование, archival/retention и backup/restore ещё не реализованы. Downgrade второй migration снимает защиту, downgrade начальной удаляет таблицы и данные; для рабочей истории применять forward migrations и резервные копии.
