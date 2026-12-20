# PHASE 4 — signals и paper simulation

Реализованы robust ask analytics, шесть видов signals, opportunity ranking и
детерминированный paper/backtest engine. Слой `app/simulation/` читает canonical
snapshots, не импортирует adapters и не вызывает marketplace API. Запуск API
не запускает paper trading. Симуляция выполняется только явной локальной командой.
Работа ограничена PHASE 4; execution, wallets, transfers и уведомлений нет.

## Robust analytics

Policy `observed-asks-v2-robust` сохраняет raw asks, floors и counts. Один самый
дешёвый ask на verified gift задаёт reference cohort, чтобы несколько источников
одного gift не увеличивали sample. Reference median, MAD, линейные quantiles
Q25/Q75 и IQR рассчитываются через Decimal. Fences по умолчанию:

```text
radius = max(6 × MAD, 0.5 × |median|, 1e-9)
MAD fence = [max(0, median − radius), median + radius]
IQR fence = [Q25 − 3 × IQR, Q75 + 3 × IQR], только IQR > 0
```

При >=3 unique gifts ask за любой fence получает `suspicious_outlier`. Это
эвристика неоднородного ask cohort, не доказательство мошенничества или неверной
цены редкого gift. Аннотация содержит public listing IDs, ask, reference median,
fences и причины. Quote остаётся в БД, raw floor/count/listings и diagnostics.

Comparable proxy использует median retained inliers, исключая сам target gift
и повторные source quotes. `comparable_count_raw`, исключённые outliers и
inlier MAD/IQR показаны отдельно; confidence снижается на retained/raw ratio.
Robust current floor/median добавлены отдельными полями. Collection Q25/Q75,
MAD/IQR описывают исходный reference cohort; IQR на малом sample имеет меньшую
защиту от contamination, поэтому он не заменяет MAD fence. Если исключено >40%
unique gifts либо retained Q75/Q25>100, reliable reference unavailable.
При недостаточном sample невозможно достоверно классифицировать outlier.

`dispersion_stddev` и CV остались diagnostics. Они не входят в valuation,
opportunity score или fill model. Stale asks не входят в robust valuation.
В тесте с 100000 TON reference сохраняется 110 TON, outlier виден, raw stddev
остаётся большим диагностическим значением. Suspicious target не заполняет order
и не становится огромной exit/mark price.

## Signals и opportunity score

Policy `ask-signals-v1`:

| Kind | Условие |
|---|---|
| potentially_underpriced | Verified target, >=3 robust attribute comparables, discount>=20%, quality>=0.10 |
| cross_market_spread | Один verified gift, разные sources, abs(relative spread)>=10%, skew<=300s |
| stale_source_warning | Source имеет только observations старше TTL |
| suspicious_outlier | Fresh verified ask за robust fences |
| insufficient_data | Нет source/fresh listings либо reliable comparable cohort |
| identity_mismatch | Identity не доказана в T либо conflicting number/attributes/collection-number |

Signal содержит aware timestamp T, source, public gift/listing/native IDs, currency,
observed/reference price, discount/spread, confidence, reasons, freshness и
snapshot/run IDs с обеими временными метками. Reference evidence ограничен 30
quotes; `evidence_available/evidence_truncated` сообщают об этом. Значение метрики
рассчитывается по всему допустимому cohort, ограничивается только evidence output.
Candidate scan <=200 с явными counts/truncation, не полный рынок.

Identity conflicts исключаются из targets и comparable pool. Cross-market
signal не сравнивает floors двух разных gifts. Неподтверждённая identity никогда
не получает opportunity score. Signal ID — hash public evidence, T и policies;
будущая часть dataset не входит в этот ID.

Opportunity score — 0..100, **heuristic rank, не вероятность прибыли**:

```text
100 × min(discount / 0.5, 1) × cross-market agreement
    × attribute comparability × rarity data quality × freshness
    × unique comparable sample / 10 × source alignment
    × partial coverage factor × retained cohort fraction × target inlier flag
```

Каждый factor ограничен 0..1. Attribute factor — доля известных совпадающих
model/backdrop/symbol; rarity factor относится к availability rarity cohort,
не к доказанному ценовому premium. Agreement использует два других fresh sources
того же gift: max(0, 1−(max ask−min ask)/median). Если их нет, agreement unavailable
с явным hypothetical quality penalty 0.5. Unknown rarity penalty 0.75, partial
coverage 0.5. Все factors/reasons и policies доступны в result. Score не калиброван.

## Paper state machine и fills

Стратегия создаёт buy intent по potentially_underpriced, default minimum score 5,
budget 1000 native units, max entry 200 и <=5 открытых/pending positions.
Intent может остаться pending/expired/rejected. Fill не следует из наличия signal.
Один entry на gift за run; после закрытия gift повторно не покупается.

| Mode | Hypothetical подтверждение |
|---|---|
| optimistic | Fresh verified текущий ask после >=1s latency; carry-in quote допустим, явно assumption |
| observed-only | >=2 независимых collector runs exact listing после intent, span>=60s, latest fresh |
| conservative | >=2 runs, >=3 при любой partial/unknown confirmation, span>=120s; adverse haircut 100bps |

Quote at intent может быть первым подтверждением. Replays одного run не считаются
повторной проверкой. Tombstone, недопустимая цена или observation gap>TTL сбрасывает
confirmation chain. Listing/gift/source/number должны совпасть; identity conflict,
stale/outlier/nonpositive ask блокируют fill. Buy ask<=limit, sell ask>=limit.
Новый complete scan не стирает partial evidence старых confirmations.

Observed-only подтверждает повторное наблюдение доступного listing в указанном
окне. Это **не** непрерывная доступность, не реальный fill и не ownership proof.
Все fills имеют `actual_execution_confirmed=false` и список assumptions.
Conservative haircut — configurable hypothetical adjustment, не измеренный slippage.

Позиция hold маркируется fresh ask того же listing/source. Take-profit/stop-loss
по 10% либо max hold 3600s создаёт sell intent. Exit fill требует observation
строго после entry, включая optimistic mode. Sell ask proxy не executable bid:
модель не подтверждает возможность resale, custody или transfer. Никаких write
операций нет. Missing/stale/outlier mark -> null unrealized/total PnL и drawdown.
Forced liquidation в конце отсутствует; открытые позиции остаются открытыми.

## Backtest и metrics

Каждый tick использует `observed_at<=T AND ingested_at<=T`, mapping known<=T и
attribute timing существующей analytics. Ticks идут по времени, default 300s.
Диапазон <=31d, <=1000 ticks, <=10000 signals и 15M оценочных fact operations.
Частичные scans не закрывают ненаблюдавшиеся listings; carry-in допустим до TTL.
Неизвестная source event time не заменяется listed_at.

Dataset сортируется, clipped по end и currency/collection; digest/version/policies
сохраняются. Future quotes/attributes/late ingestion не меняют решения прошлого.
Изменение end может менять metadata run ID, но не prefix signal/order/trade IDs.
Sampling grid может пропустить краткие opportunities между ticks. Это тест
наблюдаемой истории, не market replay с полной книгой и не walk-forward calibration.

Metrics: number_of_signals, simulated_entries/exits, open_positions, gross
realized/unrealized/total ask PnL, win/loss/breakeven, max drawdown (fraction/amount),
median closed return/time, evaluated/unevaluated signals, signal_precision_proxy.
Precision = доля positive ask returns среди closed simulated entries, с selection
bias; непроверенные signals не объявляются losses. Нет exits -> precision/median
return/time unavailable. Drawdown unavailable при любом неизвестном equity mark.

Fees по умолчанию неизвестны: `paper_trades.fees=NULL`, real_net_profit unavailable.
Gross cash/PnL не уменьшается на неизвестные или hypothetical fees. По явному
параметру считается отдельный hypothetical scenario: price×bps/10000+flat за
каждый simulated fill. `hypothetical_net_pnl` относится только к closed positions.
Результаты не являются реальной торговой доходностью, fees/FX/USD/volume/sales
velocity/realized marketplace prices не выдумываются.

## Persistence и GET API

Migration `41f42026a0401`: nullable paper fees и immutable `simulation_artifacts`.
Явный runner атомарно append-ит strategy_run, signals, orders, final position
projection, paper trades и полный artifact. Replay result ID идемпотентен;
разные run modes могут иметь одинаковые logical signal IDs, DB PK scoped run UUID.
Artifact <=2MB, larger -> explicit capacity error до insert. Source history не меняется.
PaperPosition читается через immutable artifact, mutable legacy projection не
задаёт read model. Существующие history triggers сохранены, artifact тоже append-only.

| GET | Ответ |
|---|---|
| /signals/current?collection_id=... | Ephemeral signals на stored snapshots, без записи |
| /signals | Persisted signals, kind/source filters, dedup logical IDs и run_ids |
| /signals/{id} | Stored signal либо current signal с тем же collection_id/as_of |
| /paper/positions | Run-scoped simulated states, optional state=open/closed |
| /paper/trades | Только simulated fills с hypothetical assumptions |
| /backtest/results | Run metadata/strategy/digest/metrics/limitations |

Stored routes поддерживают aware as_of, run_id, collection_id, offset/limit<=200.
Result доступен только если recorded_at<=as_of **и** end<=as_of. Closed final state
не появляется в прошлом. `state_as_of` показывает конец run; эти routes не
выдают финальную позицию за текущий реальный portfolio. Для исторического пересчёта
используется явный runner с нужным end, результат становится известен при записи.
Не более 10 artifacts/read по умолчанию, иначе 503 и просьба выбрать run_id.
GET никогда не создаёт records; POST отсутствует. DB errors возвращают safe codes.

## Реальные stored данные и проверки

Smoke использовал 413 real listing snapshots и 1239 attribute observations,
verified Lucky Locket/Fresh Socks, native PostgreSQL. Range 2026-10-11
14:07:40.266485Z–16:07:40.266485Z. Все 6 runs (2 collections × 3 modes):
0 entries, 0 exits, 0 PnL; unknown outcome metrics остались unavailable.
Fresh Socks дал 2 potentially_underpriced events/run, но score не прошёл threshold.
Lucky Locket reliable underpriced signals не дал. Есть stale/insufficient/outlier
diagnostics; unusual ask не объявлен fraud. В текущем cutoff наблюдения stale.

[Реальное evidence](evidence/phase4-paper-backtest-smoke.json) включает run IDs,
метрики, API 200 и до/после digests 13 source tables. Они совпали, source calls=0,
marketplace mutations=0. Test/fixtures не добавлялись в рабочую историю.
Сохранение synthetic fills проверено отдельно в migrated `gift_radar_test`.

Ограничения: sparse/partial history, неизвестные actual fills/bids/fees, вероятные
редкие gift premiums, heuristic thresholds, отсутствие FX и calibrated outcomes.
Нулевые real-data entries честно ограничивают результат smoke; работоспособность
buy/hold/sell state machine доказана deterministic synthetic PostgreSQL tests.
Команды и итоговые результаты checks — [README](../README.md) и
[validation evidence](evidence/phase4-final-validation.json).

Final checks: **838 passed, 1 skipped** (Redis health unavailable), 1 upstream
Kurigram deprecation warning. Из них 52 новых PHASE 4 cases, включая 17 real
PostgreSQL integration cases. Ruff PASS; Mypy PASS, 39 source files;
Alembic check: no new upgrade operations. Рабочая/test schema на 41f42026a0401.
`.env` ignored/untracked; privacy audit новых fixtures и 12 artifacts PASS.
