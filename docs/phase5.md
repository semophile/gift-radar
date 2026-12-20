# PHASE 5 — Data accumulation + strategy calibration

Реализованы verified discovery, постоянный read-only collector, historical
research/sweep, chronological holdout и GET read API. Реальная история пока
`INSUFFICIENT_HISTORY`; стратегия не подгонялась ради entries/PnL.
Sales/offers/bids/fees/FX/actual execution остаются unknown. Никаких transfers,
wallet, marketplace mutations, реальных orders или уведомлений нет.

## Verified coverage

Официальный Telegram catalogue содержит **151** base collections. Discovery
исследует ограниченные Portals search pages, проверяет явные публичные gift slugs
через Telegram GetUniqueStarGift, затем сопоставляет Tonnel candidates.
Название используется только для read query после получения официального anchor.
Каждый новый scope требует двух разных unique gift IDs/serials, согласованных
base ID/title/attributes и присутствия base ID в официальном catalogue.
Conflicting/replayed evidence отклоняется. Неудачные candidates сохраняются
как безопасные failure counts; mappings не угадываются.

| Collection | Telegram base ID | Portals | Tonnel |
|---|---|---|---|
| Lucky Locket | 5872744075014177223 | Verified PHASE 2 | Verified PHASE 2 |
| Fresh Socks | 5895603153683874485 | Verified PHASE 2 | Verified PHASE 5 |
| Snoop Dogg | 6014591077976114307 | Verified PHASE 5 | Unavailable mapping |
| Victory Medal | 5830340739074097859 | Verified PHASE 5 | Verified PHASE 5 |
| Liberty Figure | 5999298447486747746 | Verified PHASE 5 | Verified PHASE 5 |
| Perfume Bottle | 5913517067138499193 | Verified PHASE 5 | Verified PHASE 5 |

Итого scans: **6 Telegram / 6 Portals / 5 Tonnel** collections. Catalogue count
151 не означает market coverage 151. Tonnel `telegram-base:ID` — query scope,
не native source collection ID. Portals UUID остаётся отдельным source ID.
[Sanitized live evidence](evidence/phase5-discovery-20261011T173722526943Z.json)
содержит только public gift identity/attributes, catalogue и результаты проверок.
Market scans остаются partial, completeness не доказана.

## Persistent collection

`scripts/enable-collection.ps1` устанавливает current-user Windows logon shortcut
и запускает hidden supervisor. Повторный запуск защищён именованным mutex.
Supervisor перезапускает worker после выхода, слушает только loopback 8000,
использует ignored `.env` без credentials в argv. При отсутствии PostgreSQL
может запустить только прежний workspace data directory на 54339; init/reset,
volume deletion и Docker repair отсутствуют. `stop-collection.ps1` проверяет
workspace/PID/start time, останавливает только проектные процессы и удаляет
точный project shortcut. История и PostgreSQL сохраняются.

Каждый source имеет независимую coroutine, advisory lock и heartbeat owner.
Latest ended run задаёт durable next due; restart не вызывает ранний повторный
scan. Полученный cooldown сохраняется в `system_events` перед отпусканием
source lock. Рестарт читает expiry; другой источник продолжает сбор.
Hard crash до записи cooldown может потерять ещё не committed expiry: это
локальный supervisor, не HA coordinator. Discovery также соблюдает durable
cooldowns и source locks; completed/failed attempts задают следующий daily due.
Cancellation/heartbeat failure не раскрывают exception bodies или auth.

Orphan `running` runs восстанавливаются только владельцем source lock:
`failed/collector_interrupted`; ранее committed batches остаются в истории.
Heartbeat updates fenced owner ID; старый worker не перезаписывает нового.
Heartbeat — current projection, historical liveness не реконструируется.
Data freshness считается по observed_at, ingestion lag не делает старый ask свежим.

Snapshot identity остаётся listing+observed_at: exact batch replay идемпотентен.
Новый фактический read того же ask в другое время — отдельное observation,
нужное для fill confirmation. История append-only; partial scan не закрывает
отсутствующие listings. Исчезновение не считается sale.

Supervisor recovery проверен фактической остановкой worker с восстановлением
нового PID и рабочими collectors/API. Native PostgreSQL продолжал работать.
Исходные 413 listing snapshots имеют прежний PHASE 4 digest
`5d7ebe7a9a34b05f57059beee30e108d`; накопление добавляет новые observations.
[Live accumulation/restart evidence](evidence/phase5-accumulation-smoke.json).
Автозапуск установлен и проверен; фактический reboot Windows не выполнялся.
Сбор требует работающего компьютера/сети; во время sleep/offline наблюдений нет.

## Research contract

`app/research` использует canonical immutable Dataset; network/adapter calls
во время research отсутствуют. Repository читает repeatable-read/read-only
транзакцию, обе временные оси и temporal mapping evidence. Явный runner пишет
только `research_artifacts`; signals/orders/trades source tables не меняются.
Revision `72552026a0501` добавляет immutable reports и mutable collector states.
Idempotent report IDs включают dataset digest, диапазон, version и policies.
UPDATE/DELETE reports запрещены PostgreSQL trigger. Recorded_at>=end;
historical reads требуют end<=as_of и recorded_at<=as_of.

Distributions: discount к robust ask comparable median, opportunity score,
selected comparable sample size, available same-model unique gifts, freshness,
known agreement, signed same-gift cross-source spread amount/fraction.
Сохраняются min/max/median/quantiles/MAD/IQR, missing counts, stale ratio,
outlier frequency и conditional cohort basis. Unknown agreement не заменяется
наблюдавшимся нулём. Outliers маркируются и сохраняются, не становятся fair value.
Scores по-прежнему quality ranks, не вероятность прибыли.

Funnel фиксирует первое не пройденное условие каждого listing/tick:
fresh → verified identity → inlier → comparables → attribute cohort → discount
→ confidence → optional known agreement → score → budget/capacity/identity
→ buy intent → hypothetical fill → exit. Fill failures считаются отдельными
order/tick attempts. Повторный carried listing на другом tick может повторно
попасть в счётчики; это не число уникальных сделок или независимых исходов.
`signals` в Trial — potentially_underpriced events; остальные виды signal
доступны отдельно в signal_counts. Ограничение candidate scan явно маркируется.

## Predeclared threshold sensitivity

Default sweep: baseline + 12 one-factor-at-a-time variants. Все варианты
сохраняют остальные параметры baseline; interactions полного Cartesian grid
не исследуются. Никакие варианты автоматически не применяются.

| Parameter | Baseline | Research values |
|---|---|---|
| Minimum opportunity score | 5 | 1, 10 |
| Discount fraction | 0.20 | 0.10, 0.30 |
| Minimum unique comparable gifts | 3 | 2, 5 |
| Minimum known source agreement | No hard gate; unknown penalty | 0.5, 0.8 |
| Freshness TTL seconds | 900 | 300, 1800 |
| Observed-only confirmation span seconds | 60 | 120, 300 |

Agreement использует независимые reference sources той же verified gift identity;
при нехватке двух других источников значение unavailable. Это PHASE 4 правило,
не замена на guessed cross-source similarity. Reference comparisons могут
использовать attribute cohorts других gifts; evidence/factors сохранены.

## Walk-forward and sufficiency

Calibration=[start,split], validation=(split,end]. Historical signals/fills
видят только observed_at/ingested_at<=T. Validation starts flat, доступный
carry-in quote разрешён, calibration positions/PnL не переносятся. Exit
observations строго позже entry. Trial parameters и eligibility выбираются
только на calibration, затем замораживаются до чтения validation results.
Selection objective — calibration median closed gross ask return, затем lower
drawdown; real/net profit не оптимизируется. Нет re-ranking по holdout.

Если calibration не проходит sufficiency, selected_variant=NULL и holdout
оценивает baseline. Planning rules v1 для КАЖДОГО периода:
actual observation span>=7 days, >=1000 observations, >=100 independent collector
runs, >=30 unique gifts, stale ratio<=0.20, known agreement coverage>=0.20,
>=30 closed hypothetical ask outcomes и no candidate truncation.
Sufficiency score — среднее нормированных quality ratios, не power analysis.
Один хронологический holdout не доказывает parameter stability на множестве folds;
показывается только calibration fill sensitivity и соответствующее ограничение.

Recommended additional observations — deficit относительно 1000 в каждом
периоде; recommended days — сумма deficits actual spans до двух отдельных недель.
Deficits — ориентир для новых заранее фиксированных окон после накопления,
старые immutable reports и их past observations не дополняются задним числом.
Это planning estimate, не обещание достаточного outcome dataset. Календарное
время не исправляет unknown agreement, sparse cohorts, partial scans и отсутствие
exits. Рост stale carried listings/candidate truncation требует отдельного
исследования coverage и заранее определённых cohorts, без ослабления score.

## Почему 413 snapshots дали 0 entries

Исходное окно PHASE 4: 2026-10-11 14:07:40.266485Z–16:07:40.266485Z,
split 15:07:40.266485Z. [Fresh Socks report](evidence/phase5-fresh-socks-original-history.json):
два signals, 0 intents/fills/exits. Scores **0.8422 / 0.6997** при threshold 5:
три comparables, совпадает один из трёх атрибутов, sample factor .3,
unknown agreement factor .5, unknown rarity factor .75, partial factor .5,
freshness/source skew penalties. Это явные сохранённые decomposition factors.
Сам низкий ask не разрешает бумажный entry. Кроме того, 906 candidate ticks
stale, 186 collection-only fallback, 31 suspicious outlier; это повторяемые
listing/tick diagnostics, не 906 разных listings.

[Lucky Locket report](evidence/phase5-lucky-locket-original-history.json):
0 reliable underpriced signals; stale 1117 candidate ticks, collection-only
fallback 315, insufficient/discount/confidence/outlier gates. Два периода имеют
по несколько независимых source runs и очень короткие фактические observation
spans. Actual sales/fills отсутствуют, trading edge не подтверждён.

Дополнительный заранее фиксированный час 18:15Z–19:15Z, split 18:45Z:
[Fresh Socks](evidence/phase5-fresh-socks-accumulated-history.json) дал 10 baseline
signals, [Lucky Locket](evidence/phase5-lucky-locket-accumulated-history.json) — 8;
в обоих случаях **0 baseline intents/fills/exits** из-за scores<5.
Только research score=1 вариант создал 4 / 1 calibration intents соответственно,
но **0 fills**: insufficient independent post-intent observations, stale
availability, order expiry. Missing listing не означает исполнение или sale.
Validation не выбирала этот вариант; рабочий threshold остался 5.
Оба отчёта `INSUFFICIENT_HISTORY`, рекомендованный span deficit около 14 дней.
Fresh Socks дополнительно требует 769+731=1500 observations до planning targets
в этих двух периодах; качество/closed outcomes всё равно должны проверяться.

## Read API and capacity

| GET route | Data |
|---|---|
| /research/collector-status | Per-source owner heartbeat, last run, observed freshness, cooldown |
| /research/discovery-status | Last safe discovery status/evidence, next due |
| /research/dataset-growth | Source/currency counts, hourly observations, verified mappings |
| /research/dashboard | Collector/discovery/growth/recent-report read models |
| /research/reports | Metadata, collection/as-of filter, bounded latest list |
| /research/reports/{id} | Immutable full report + recorded_at |
| /research/reports/{id}/rejection-funnel | Baseline full-history diagnostic, calibration and validation |
| /research/reports/{id}/threshold-sweep | Calibration variants: signals → intents → fills → exits |
| /research/reports/{id}/walk-forward | Frozen selection/holdout/sufficiency/sensitivity |
| /research/reports/{id}/signal-counts | All signal kinds for evaluated calibration/validation variant |
| /research/reports/{id}/paper-performance | Gross ask proxy metrics, hypothetical fees separate |
| /research/reports/{id}/sufficiency | Unknowns, deficits, planning assumptions |

GET transactions read-only; no marketplace calls/order creation. Future/naive
as_of/invalid IDs or bounds → 422; report unavailable at cutoff → 404;
storage failure → safe 503. Report list default 10/max20, truncation explicit;
dashboard recent reports bounded10. Dataset growth counts observations, not sales.
Past heartbeat projection unavailable, не ложная historical liveness.

Research bounds: 31-day range, 250 ticks/period (policy permits up to 2000),
25 variants, 60M estimated work units, 30K facts/table, 4MB artifact defaults.
Underlying PHASE 4 backtest has additional work/signal/tick limits.
Resource capacity errors explicit; no hidden downsampling or skipped variants.
Long/dense windows могут требовать заранее выбранной более редкой decision grid
или отдельной работы над indexed replay/cohorts; grid задаётся в report и меняет
simulation opportunities. Нельзя увеличением grid обещать performance/стабильность
или подбирать grid по validation. Это bounded research engine, не production
large-history backtesting cluster.

## Verification

Deterministic two-period synthetic fixture содержит 154 public quote facts;
synthetic outcomes не добавлялись в рабочую БД. PostgreSQL tests выполняются
только в migrated `gift_radar_test`: immutable/idempotent reports, read API,
as-of/end/recorded cutoffs, late ingestion freshness, zero source-table changes,
source locks, orphan recovery, interval/owner fencing, durable cooldown.
Synthetic walk-forward меняет только validation prices: calibration trials и
selection остаются прежними. Missing sources/agreements, capacity, no forced
selection при недостаточной истории проверены. PHASE 0–4 regression tests сохранены.

Фактические финальные checks и privacy audit:
[PHASE 5 validation](evidence/phase5-final-validation.json).
Новые dependencies отсутствуют; Redis health skip не препятствует native сбору.
Работа останавливается после PHASE 5, реальный execution отсутствует.
