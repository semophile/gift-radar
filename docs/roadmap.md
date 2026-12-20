# Этапы

## PHASE 0 — Research + architecture

Официальные API и библиотеки проверены; решения, ограничения, credentials risks и service/data boundaries задокументированы. Это source audit, не подтверждение авторизованных marketplace integrations.

## PHASE 1 — Data foundation

Реализованы config, canonical models, adapter contract, read-only Telegram transport, PostgreSQL schema/migration, append listing/collection observations, collector runs, safe errors и health. Redis подключён как инфраструктура с healthcheck. Есть fixtures, unit/integration tests и Docker Compose. Фактические команды и результаты проверки — README; этот документ не утверждает live доступ без credentials.

Перед длительным сбором: предоставить отдельную session, провести read-only smoke test, измерить coverage/FLOOD_WAIT/schema drift, настроить collection IDs и хранение. Для production дополнительно backup/restore, secret management, dependency review и singleton collector deployment. PHASE 1 не обещает готовый HA service.

## PHASE 2 — Дополнительные рынки и качество данных

**PHASE 2 закрыта для bounded read-only scopes 2026-10-11**; [phase2.md](phase2.md).
Authenticated Telegram подтвердил две Portals коллекции и одну Tonnel.
Последний actual ingestion: 40 Portals observations, 18 Tonnel, 80 Telegram quotes.
Предыдущий отказ Tonnel не остановил commits других источников.
Сохранено 11 sanitized fixtures; bounded pagination, Portals listing age,
ingestion lag и live price unit проверены. Tonnel source listing timestamp/feed
latency и provider numeric quota window остаются unknown.
[Доказательства и ограничения](phase2-live-smoke.md). Sales/offers capabilities=false
по текущему заданию допустимы. Исторические exit evidence PHASE 2 сохранены.
Ниже общий scope этапа; дополнительные рынки не заявлены работающими.

1. Проверить допустимый read API/auth контракт Portals и Tonnel; wrappers использовать как справку, не blind dependency.
2. Обобщить source scope/scheduler и изолировать отдельные tasks; добавить provider-specific health и rate-limit cooldown.
3. Согласовать canonical collection/gift aliases, provenance, timestamp/валюты и dedup; сохранять подтверждённые sale IDs.
4. Контрактные fixtures и integration smoke tests с безопасным credential scope; различать partial coverage, задержку и реальные нулевые значения.
5. При доступном официальном key scope рассмотреть Getgems; GiftAsset — дополнительный проверяемый источник. Fragment/MRKT не включать без стабильного подтверждённого источника.

Выходной критерий текущего задания: реальные read-only listings Portals/Tonnel,
доказанные mappings/pagination, очищенные live fixtures, измерение freshness,
запись в PostgreSQL и изоляция ошибок. Sales/offers включаются только после
подтверждения контракта. Сам факт существования tables sales/offers не означает
наличие данных; пригодность истории для обучения относится к будущим фазам.

## PHASE 3 — Read-only snapshot analytics

Реализованы observed floors/history, best asks, signed source spreads, dispersion,
freshness/TTL, window change/volatility proxies, hierarchical ask comparables,
attribute/rarity cohort proxies, quality confidence и non-actionable anomalies.
GET API поддерживает as-of; scheduler имеет независимые source locks.
[Контракт](analytics.md), [реальный PostgreSQL smoke и tests](phase3.md).
Sales/offers/fees/FX unavailable, confidence uncalibrated. Sparse live history
ограничивает фактически доступные окна.

## PHASE 4 — Signals и paper/backtest simulation

Реализованы robust outlier annotations/median/MAD/IQR, шесть signals, opportunity
quality ranking, три hypothetical fill modes, paper buy/hold/sell, chronological
as-of backtest, gross ask PnL и GET API. Реальные stored snapshots проверены без
изменения source history. Нулевые real-data entries не выданы за прибыльность.
[Контракт и evidence](phase4.md). Real execution отсутствует.

## PHASE 5 — Data accumulation + strategy calibration

Verified discovery расширила scopes до 6 Telegram / 6 Portals / 5 Tonnel;
catalogue 151 не выдаётся за полный market coverage. Постоянный collector
работает через Windows supervisor/native PostgreSQL, восстанавливается после
restart, сохраняет историю и due/cooldown. Historical research имеет
rejection funnel, distributions, OFAT threshold sensitivity и frozen
chronological calibration/validation. GET API читает status/growth/reports.
Реальные окна пока INSUFFICIENT_HISTORY; baseline entries/fills не подгонялись.
[Контракт и evidence](phase5.md). Работа останавливается после PHASE 5.

## PHASE 6 — Будущее отдельное задание

Sales-based fair value, calibrated fills/slippage, walk-forward/out-of-sample
validation требуют достаточной подтверждённой истории. ML — после outcome dataset.
ML/execution не начаты; [исходный future design](analytics-future-design.md).

## PHASE 7–8 — Отдельное задание

Semi-auto и auto execution запрещены в текущем scope. Потребуются отдельное разрешение, доказанный out-of-sample edge, isolated execution module, risk engine с правом veto, exposure/loss/drawdown limits и kill switch. Не добавлять dormant buy/wallet code заранее.
