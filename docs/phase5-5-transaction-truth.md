# PHASE 5.5 — Transaction truth / executable value

Режим остаётся read-only/paper; `trading_enabled=false`. Новая история официальных наблюдений и confirmed transitions не заменяет существующие listings, PHASE 4 score или ask-learning. Существующая история не обновляется и не удаляется. Свежий provider poll не превращает старую sale date в свежую сделку.

## Evidence hierarchy

Telegram [getUniqueStarGiftValueInfo](https://core.telegram.org/method/payments.getUniqueStarGiftValueInfo) принимает официальный gift slug. [Ответ](https://core.telegram.org/constructor/payments.uniqueStarGiftValueInfo) содержит оценку и необязательные last resale facts/aggregates в минимальных единицах указанной фиатной валюты. Это reported latest-sale feed, а не полная история сделок. Отсутствующие optional fields остаются unknown; currency/price не переводятся в TON/XTR.

- Historical baseline/backfill сохраняется как provider claim, не новая live sale.
- `CONFIRMED_OFFICIAL_SALE` — строго более новый last-sale event после предыдущего официального наблюдения. Сохранённые baseline/provider snapshot IDs показывают, чем подтверждён переход. Exact retry не создаёт вторую сделку.
- `FRAGMENT_CONFIRMED` — Telegram сообщил venue Fragment. Это не проверка всего каталога Fragment.
- `CONFIRMED_LISTING_EXECUTION` требует отдельный verified fixed-price receipt, связанный с конкретным gift/listing, с исключёнными offer/auction, согласованными clocks, двумя независимыми неизменными pre-event asks и freshness. Стабильный ask, disappearance и provider fiat quote таких доказательств не дают. Production native execution price/currency остаются NULL.
- `OWNER_CHANGED` — corroboration; transfer/gift не продажа. Public owner сравнивается защищённым fingerprint; raw owner data не публикуется read API.
- `UNLISTED_AMBIGUOUS` возникает только из явного `missing_unconfirmed` и соответствующего complete scan. Partial scan не создаёт disappearance.
- `RELISTED` описывает возвращение после такого missing observation. Второй sale event автоматически не создаётся.
- `ACTIVE_CENSORED` означает последний свежий listed observation. Это не доказательство непрерывной доступности или гарантированный negative label.

[starGiftUnique](https://core.telegram.org/constructor/starGiftUnique) даёт canonical identity и optional NFT address. [TON NFT transfer](https://github.com/ton-blockchain/TEPs/blob/master/text/0062-nft-standard.md) меняет ownership и сам по себе не доказывает sale.

## Event time и knowledge time

Во всех read models cutoff применяется отдельно к `observed_at <= T` и `ingested_at <= T`; official event также должен быть `event_at <= T`. Историческая продажа, узнанная сегодня, не становится доступной вчерашним features. Source mappings учитываются по `created_at`; mutable `Listing.active`, сегодняшняя freshness/verification не используются как исторический факт.

Read-only lifecycle реконструируется из source snapshots, scans, attributes, owner/provider observations и новых official events. Missing records без собственного URL наследуют только ранее наблюдавшуюся verified identity той же immutable listing reference. Attributes и baseline для shadow features выбираются на фактический prediction cutoff, никогда из будущего.

Scan evidence сопоставляется по `(run_id, source, collection_id, currency)`. Complete TON scan не подменяет partial XTR scan того же run; другой collection/source также не доказывает отсутствие gift. `NONE` используется только как fallback явно пустого collection scan при отсутствии currency-specific записи. Partial absence полностью игнорируется как gift observation: предыдущая presence сохраняется со своей исходной freshness, без ложного UNKNOWN/relisting и без обновления last-seen timestamp.

Хранятся source/listing/gift IDs, slug при наличии официального evidence, attributes, first/last observation, native price/currency, repricing/relisting, official last-sale facts и clocks. `first_seen_at` не называется actual listing start; event time для missing/owner change неизвестен.

## Research metrics

`/sales/liquidity` возвращает confirmed event count, strict execution count, ambiguous/current censored listings, observed relisting/repricing, listing observed age, provider fiat anchors и свежие ask medians с раздельными currencies. Все показатели относятся к observed coverage; `market_volume`, real-market liquidity и неизмеримые FX gaps остаются unavailable.

Time-to-sale показывается как `time_from_first_observation_to_confirmed_sale`: P25/median/P75 известного нижнего ограничения, а `actual_time_to_sale=null`. Это survival-biased sample подтверждённых gifts, не обещание срока выхода. Older sale claims до first observation не входят в этот duration sample.

Для 1h/6h/24h/72h/7d выделяются matured observed gift cohorts и right-censored immature gifts. При менее 20 matured gifts доля недоступна. При достаточной выборке reported fraction — наблюдаемый confirmed-sale lower bound, не calibrated sale probability. Left-truncation неизвестного actual listed_at и пропущенные/ambiguous события явно указаны. Неподтверждённые disappearance не становятся negative labels.

Attribute premiums для model/backdrop/symbol и всех сочетаний считаются только в одной verified collection/currency. Sale premium требует verified native receipt prices и минимум 20 разных gifts; repeated sales одного gift не раздувают comparables. Применяется median и shrinkage `n/(n+20)`. Ask premium возвращается отдельно как proxy, с собственным sample gate; отсутствие native sale samples нельзя компенсировать asks или provider USD.

## Executable value и shadow research

`/sales/executable-value` возвращает 1h/6h/24h/72h/7d, estimate/range, counts, data age, coverage/confidence/limitations. До validated exit/liquidity evidence horizon estimates и exit probabilities остаются **UNAVAILABLE**. Native receipt price distribution и provider fiat anchors показываются раздельно; их медиана не называется executable value.

Отдельный shadow research сравнивает transparent baseline, horizon classifier и survival approach на chronological holdout. Реальный bridge использует frozen historical listing features после известного provider baseline, official transitions как outcomes и **не создаёт continuity proof из discrete asks**. Нет достаточных verified negatives/history — `INSUFFICIENT_HISTORY`. Ask-learning модель не заменяется. Calibration/Brier/log-loss/deciles и Opportunity Score V2 остаются research-only; unknown costs/probability не превращаются в число прибыли.

## API и нагрузка

Все routes — GET, без marketplace вызовов, обучения, model/history persistence и SQL mutations. `/sales/model-status` выполняет только bounded eligibility calculation, с `training_triggered=false`; будущая достаточная выборка также не запускает обучение по GET. Explicit research training отделён от read API. Monitor использует лёгкий `/sales/status`.

| Route | Scope / назначение |
|---|---|
| `/sales/status` | Лёгкие global counts и freshness; monitor |
| `/sales/recent` | Новые confirmed transitions, не historical claim tape |
| `/sales/lifecycles` | `collection_id`, `currency=TON|XTR`, optional `as_of`, limit |
| `/sales/liquidity` | Та же collection/currency/as-of scope; observed-only metrics |
| `/sales/executable-value` | Horizon availability и раздельные fiat/native anchors |
| `/sales/model-status` | Actual stored observations → bounded shadow research status |

Transactions используют `REPEATABLE READ, READ ONLY`; requests ограничены timeout и row capacity. Historical quote loading сохраняет первый observation, последние два и status/price transitions, а repeated unchanged asks не перечитываются в Python миллионами. Очищаются только временные read projections в памяти; PostgreSQL history append-only. Attribute loading сохраняет first/changes. Exceeding capacity возвращает безопасный 503; exception/request bodies не публикуются.

`/sales/status` возвращает `confirmed_sales_count`, `confirmed_listing_executions`, `historical_last_sale_claims`, `provider_observations`, `owner_observations`, `ambiguous_delistings`, `relisted_listings`, `median_time_to_sale_seconds`, `sale_model`, `latest_provider_observed_at`, `provider_data_age_seconds`, `trading_enabled`, `complete`. Global actual median time-to-sale неизвестен; scoped observed lower-bound duration доступен отдельно. Для реальных current data native executions остаются 0.

## Проверки и фактический smoke

Deterministic tests проверяют old sale baseline, disappearance/partial scans, owner transfers, relisting, receipt gates/offer/auction, stale values, dual-clock as-of, independent currencies, mature/censored cohorts, protected premiums и zero-mutation pure calculations. PostgreSQL tests проверяют compressed lifecycle, все GET routes без SQL writes/row-count изменений, late ingestion, privacy и отсутствие ложного complete disappearance.

Synthetic verified receipts доказывают gate logic; не объявляются найденными live marketplace executions.

## Фактический Telegram spike

Проверка 12 октября 2026 использовала существующие verified slugs из native
PostgreSQL и тот же Telegram session. Первоначальный небольшой sample: **10 gifts
из 5 collections**, каждый опрошен дважды; **20 успешных value RPC, 0 failures**.

| Поле | Реальный результат |
|---|---|
| last_sale_date / last_sale_price | 8 из 10 / 8 из 10 |
| currency | RUB у всех 10; provider fiat representation |
| last_sale_on_fragment | 0 из 10 |
| floor_price | 9 из 10 |
| average_price | 10 из 10 |
| Повторная last-sale/value/floor/average evidence | Совпала у всех 10 |
| listed_count | Совпал у 8 из 10; live inventory может меняться |
| Existing history linkage | 50 Telegram listing observations для того же sample |
| Новая live sale transition | Не наблюдалась |

[Spike evidence](evidence/phase5-5-value-info-spike.json) и sanitized fixture
`tests/fixtures/live/telegram-value-info-spike.json` сохраняют только allowlisted
public gift identity и provider fields. Это полезный historical latest-sale feed,
но не full trade tape. Отсутствие FloodWait в этом sample не доказывает контракт
rate limits; наш watcher ограничен отдельным консервативным бюджетом.

## Watcher и исправления, найденные live verification

Используется существующий `TelegramAdapter`, без второго collector или нового
Telegram client. Один проверяемый gift обычно требует двух RPC: strict unique
identity/owner observation и official value. Бюджет **20 watcher RPC/час** включает
retries, сохраняется в append-only ledger и не обнуляется restart. Watch tick —
300 секунд; ожидание бюджета не означает разрешение обходить его. Initial legacy
spike консервативно учитывается до часа после завершения. Priority selection и
backfill ограничены; partial scans не запускают массовую disappearance проверку.

Final live verification выявила canonical slug defect: repository хранит lowercase,
а Telegram возвращает CamelCase. Case-sensitive comparison отвергало валидные
responses. Исправлено только сравнение того же slug и сохранение canonical target;
unique ID/base collection/number checks не ослаблялись. Неудачные attempts и backoff
не удалялись. До исправления useful owner/value pairs не сохранялись; исходные
listing collectors при этом продолжали работать.

После исправления **две регулярные owner/value пары сохранены**, latest run —
`ok`, 1 saved, 0 failed. На cutoff `2026-10-12T06:26:32.961204Z` накоплено **22
provider polls, 2 owner observations, 9 distinct historical last-sale claims и 0
новых official transitions**. Старое событие, обнаруженное при новом backfill,
осталось historical claim. Raw owner IDs, адреса и HMAC fingerprints в fixtures
и read API не публикуются. [Live watcher proof](evidence/phase5-5-final-sales-watcher-smoke.json)
подтверждает completed identity/value RPC для одного gift; последующее успешное
обновление видно в [accumulation report](evidence/collection-72h-report.json).
Финальный [runtime health](evidence/phase5-5-final-runtime-health.json) на 09:36:52 MSK
подтвердил уже **3 owner observations / 23 provider polls**, latest run ok/1 saved/0
failed, hourly RPC budget 20/20; все три collectors fresh, learning alive, одно видимое
monitor окно с читаемыми API ONLINE и SALES EVIDENCE. Новых official transitions — 0.

Также исправлен research loading defect: compression unchanged asks теперь сохраняет
первый listed observation после фактического знания official baseline по обоим
clocks. Frozen episode не сдвигается к latest asks при каждом новом cutoff. Две
PostgreSQL regression проверки покрывают stable episode и поздний baseline.

## Final runtime / research verification

- Additive migrations `b1122026a0701` и `c1122026a0801` применены к существующей
  native PostgreSQL; original history не очищена. Historical prefix integrity — PASS;
  duplicate listing observation keys — 0.
- Все шесть GET routes прошли реальный smoke. As-of counts не изменились от чтения;
  future cutoff и RUB/native currency mixing отклонены; GET не обучает модель.
  [Read-model evidence](evidence/phase5-5-live-read-model-smoke.json).
- При controlled API-only fault тот же supervisor восстановил worker за **12.36 s**.
  PostgreSQL и learning process не менялись. Последние исправления загружены через
  последовательный restart существующего API, без второго collector.
- Telegram, Portals и Tonnel runtime alive/fresh; scans остаются partial. Learning
  worker alive. Все три existing Startup shortcuts имеют правильные targets/paths;
  collector/learning/monitor instance locks заняты одним runtime. Collector autostart
  не переписывался. [Runtime evidence](evidence/phase5-5-runtime-verification.json).
- Видимый `Gift Radar - Live Monitor` — один экземпляр. Windows PowerShell 5.1
  parser/ASCII/live GET и OFFLINE→ONLINE smoke — PASS; compact SALES EVIDENCE block
  показывает unknown duration и INSUFFICIENT_HISTORY. Windows не перезагружалась.
- Explicit [real shadow research](evidence/phase5-5-sale-shadow-research-final.json)
  на cutoff `2026-10-12T06:20:00Z`: 0 positive и 0 proven negative labels. Для 1h
  два зрелых followups censored/excluded, потому discrete asks не доказывают continuous
  exposure. Остальные horizons ещё immature. KM records/events — 0, P25/P50/P75 —
  null. **INSUFFICIENT_HISTORY**, ни calibrated percentages, ни real A/B/C winner нет.
  Actual classifier/calibration/chronological validation tested только на deterministic
  synthetic dataset, что не подтверждает рыночное качество. Ask-learning не заменён.
- [Real strict paper backtest](evidence/phase5-5-confirmed-paper-real.json), сохранённое
  окно `06:10–06:20 UTC`: **0 entries, 0 exits**. Proof producer/native receipts не
  выдуманы; PnL classification — MARK_TO_MODEL, real/net profit unavailable.
- Executable value на всех пяти horizons — **UNAVAILABLE / INSUFFICIENT**. Official
  RUB anchors не являются TON/XTR execution prices. Fees, FX, full transaction coverage
  и validated exit probabilities неизвестны; Opportunity V2 не выдаёт profit score.
- [Final validation](evidence/phase5-5-final-validation.json): **1035 pytest PASS,
  1 skipped Redis integration**, including native PostgreSQL integration tests;
  Ruff PASS; Mypy PASS, 70 source files. Один known Kurigram/asyncio deprecation
  warning не скрыт. Thresholds не изменены, `trading_enabled=false`.

## Итог PHASE 5.5

| Проверка | Статус |
|---|---|
| Official value API | PASS, sample 10 × 2 |
| Last-sale evidence | 8/10 initial sample; 9 historical claims stored at final report cutoff |
| Live sale confirmation | NOT OBSERVED: 0 new events; confirmation/idempotence logic tests PASS |
| Disappearances treated as sales | NO |
| Partial scans / lifecycle | PASS |
| Watcher / autostart / runtime / visible monitor | PASS |
| Executable value / sale model / actual time-to-sale | INSUFFICIENT; no invented estimate or probability |
| Survival research | A/B/C pipeline tested; real history INSUFFICIENT_HISTORY |
| Paper confirmed-evidence mode | PASS, fail-closed, 0 real-history fills |
| Real trading / transfers / wallet signing | NO |
| Existing collectors | Operational; enrichment/recovery added, controlled API restarts; autostart retained |
| Tests / Ruff / Mypy | 1035 PASS + 1 skip / PASS / PASS |

Локальный сбор продолжает окно до **15 октября 2026, 00:57:35 MSK**. На промежуточном
cutoff 09:26:32 MSK в БД 62 990 snapshots, из них 43 525 поступили после начала окна.
Это observations, не независимые сделки. [72-hour report](evidence/collection-72h-report.md)
остаётся COLLECTING/NOT_COMPLETE; три дня сами по себе не гарантируют достаточность
history или валидную торговую модель. Новые функции и real execution после PHASE 5.5
не добавляются.
