# PHASE 3–4 — аналитика наблюдаемых asks

Реализован read-only слой `app/analytics/` поверх PostgreSQL snapshots. Результаты
на реальной истории — [phase3.md](phase3.md). Sales/offers не подтверждены.
Fair value по сделкам, volume, sales velocity, realized price, trade liquidity,
profit, fees и FX возвращаются как `value=null, status=unavailable, confidence=0`
с причиной. Исходный sales/simulation design сохранён в [future design](analytics-future-design.md).

## Время, identity и coverage

Запрос фиксирует aware `as_of=T` и читает БД в одной транзакции
`REPEATABLE READ, READ ONLY`. Quote/scan/attribute допускается только при
`observed_at<=T` **и** `ingested_at<=T`. Latest snapshot выбирается для каждого
listing до status filter; tombstone missing_unconfirmed вытесняет цену, не sale.
Mutable listings.active/last_observed_at и сегодняшнее состояние Gift не
используются для исторической цены.

Cross-market identity требует snapshot provenance, совпадающего с CollectionAlias,
и created_at<=T. История учитывает время доступности mapping evidence.
Telegram identity берётся из публичного slug официального snapshot. Marketplace
UUID/serial не становятся Telegram ID. Attributes выбираются по gift/source с
observed_at<=quote.observed_at и ingested_at<=T; будущие данные не попадают в прошлое.

TTL по умолчанию 900s от observed_at. При age>TTL quote stale и исключён из цен.
Это возраст нашего наблюдения, не latency provider feed и не listed_at;
listed_at Tonnel/Telegram остаётся null. Partial scan сохраняет старые наблюдения
до TTL. `market_complete=false` всегда; observed count не total inventory.

## Цены и spread

Одна collection/currency и выбранные filters:

- floor = минимальный fresh ask наблюдаемого поднабора;
- source best ask содержит публичные IDs, времена, age/stale и attributes;
- gift/attribute floors группируют fresh verified quotes;
- median_ask_proxy = median свежих asks;
- dispersion_stddev = population stddev asks; dispersion_cv = stddev/mean; diagnostic only в PHASE 4;
- listing_count_observed включает stale latest listed records; fresh/stale counts
  представлены отдельно. Unique gift count относится к fresh verified records.

Combined prices требуют proof identity, известного в T. Source ask может иметь
identity_verified=false, но не становится combined floor. Атрибуты объединяются
по точным canonical labels внутри verified collection, не по source document IDs.

Spread A→B = ask_B−ask_A; relative = (ask_B−ask_A)/ask_A. Знак сохранён.
При gift filter сравнивается один gift; collection floors могут относиться к разным
gifts, поэтому есть `same_gift`. При skew>300s или missing fresh verified source
spread unavailable. Нулевой знаменатель не даёт relative значение.
Это ask comparison proxy, не executable arbitrage/profit.

TON и XTR независимы. Portals GRAM — подтверждённое название той же native coin
под legacy canonical ключом TON; [PHASE 2 evidence](phase2-live-smoke.md).
USD/FX conversion не выполняется. Вычисления цен/stddev используют Decimal.

## История и окна

История строится по источникам и combined observed floor на events scan/quote/mapping,
доступности attribute при filter, boundaries и expiry TTL. Availability =
max(observed_at, ingested_at). Каждый point использует тот же as-of View.
Latest baseline до start загружается отдельно, сохраняя carry-in наблюдения.

Change = floor(T)−floor(T−W); relative делится на известный ненулевой baseline.
Missing endpoint/window вне loaded history → unavailable. Default windows 1h/6h/24h.
Volatility proxy = sample stddev fractional returns между последовательными
**scan** floors. Нужны >=3 scan points, известные endpoints, положительные цены
и gaps<=TTL; missing path → unavailable. Не annualized: scan spacing неравномерный,
состав partial выборки меняется. Quote/TTL events не увеличивают sample volatility.
Combined timeline не атомарна между источниками: её volatility unavailable с
reason=cross_market_timeline_not_atomic; floor history и endpoint changes доступны.

## Comparables, attributes и rarity

Target исключается целиком, включая quotes других источников. Pool — та же verified
collection/currency, fresh quotes со skew относительно target<=300s. Каждый другой
gift даёт один best ask. Fallback: model+backdrop+symbol → model+backdrop →
model+symbol → model → collection; минимум три уникальных других gifts.
Результат содержит level и public comparable IDs/prices. Stale target,
unverified identity или малая выборка → unavailable. Collection fallback штрафуется.

Estimate ask proxy = median comparable asks. Discount proxy =
(reference−target)/reference. Attribute premium ratio proxy = median attribute
cohort / median collection pool без target. Это сравнение asks, не причинный premium
и не exit price. Отбор по attributes не является моделью realized fair value.

Rarity-matched ask proxy использует известные rarity_permille в пределах ±2 по всем
известным target fields. Unknown rarity не превращается в нейтральный коэффициент.
При частично известных fields quality ×known_fields/3 с явным reason.
Calibrated rarity premium unavailable: подтверждённых sales/calibration нет.

## Confidence observed-asks-v1

Каждая price/count metric содержит score, factors и reasons. Это uncalibrated
**data-quality proxy**, не probability, forecast accuracy или market coverage:

```
sample    = min(unique_gifts / 10, 1)
freshness = mean(max(0, 1 - age / (2 * TTL)))
coverage  = 1, если все relevant latest scans complete, иначе 0.5
alignment = max(0, 1 - observation_span / (2 * max_skew))
score     = 0.85 * sample * freshness * coverage * alignment
```

Combined prices дополнительно ×доля ожидаемых fresh sources (TON: три; XTR: Telegram).
Unverified identity получает ×0.5; collection comparable fallback ×0.5. Discount
quality учитывает target и ограничена reference cohort quality. Volatility quality
= min(scan scores)×min(return_count/10,1); change quality = min(endpoint scores).
Все thresholds — явно versioned heuristic Policy в response, не calibration.
Unknown метрика имеет score=0 и конкретную причину.

## Anomalies

Potential_underpriced_ask_proxy требует discount>=20%, confidence>=0.10 и attribute
cohort >=3 gifts. Collection-only fallback не становится сигналом. `actionable=false`,
expected_profit=null. /analytics/opportunities не пишет signals; отдельный
PHASE 4 runner сохраняет simulation signals. Execution/notifications отсутствуют.
Максимум 200 кандидатов в порядке дешёвых asks; counts/truncation явно возвращаются.
Это bounded scan наблюдений, не обещание найти все anomalies рынка.

## GET API и limits

Общие query: collection_id (Telegram base ID), currency, aware as_of, gift_id
(внутренний UUID read model), model/backdrop/symbol, stale_after_seconds,
max_source_skew_seconds. Labels — точные canonical strings.

| Endpoint | Read model |
|---|---|
| /analytics/current | Floors/counts/dispersion/source freshness/unknowns |
| /analytics/compare | Current + signed source spreads |
| /analytics/history | Source floor series и окна |
| /analytics/listings | Public asks, offset/limit/include_stale |
| /analytics/listings/{UUID}/comparables | Comparable/attribute/rarity ask proxies |
| /analytics/opportunities | Bounded non-actionable anomalies |

History<=31d, 2–500 output points/source; <=6 windows, 1s–31d. Output truncation
явная, window calculations используют все loaded points. Listings limit<=500,
opportunities limit<=200. Default max_rows=50000/query; history work budget
5000000 fact/event operations/series. Превышение → 503 analytics_capacity_exceeded,
без silent sampling. Timeout 30s; bounded CPU work вне event loop. Timeout response
не гарантирует немедленную остановку уже запущенного Python thread.

Future as_of/naive time/invalid limits → 422, unavailable listing in T → 404,
missing data → 200 с null/unavailable, DB error → 503 analytics_unavailable.
Exception bodies не раскрываются. API requests не вызывают marketplaces/collectors.
PHASE 3 не потребовала migrations/dependencies. PHASE 4 добавляет robust fields,
inlier comparable median/MAD/IQR, явные outlier annotations и versioned policy
`observed-asks-v2-robust`; raw floor/count/history сохранены. Stddev не входит в
valuation/ranking. [Формулы и ограничения PHASE 4](phase4.md).
