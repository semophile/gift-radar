# Отдельный shadow research продаж и времени выхода

`app/sales/research.py` не заменяет ask-learning, PHASE 4 score, collectors или trading
thresholds. Это отдельные bounded чистые расчёты над frozen input models. Модуль не
делает HTTP/MTProto calls, SQL writes, transfers, orders или notifications. Все
реальные trading modes остаются выключены.

Реальная история пока не даёт основания публиковать sale probabilities:
исторический `last_sale_*` при первом polling не является новым sale label, а
повторные partial listings не дают гарантированного непрерывного negative exposure.
`INSUFFICIENT_HISTORY` в такой ситуации — содержательный результат.

## Данные и метки

`SaleResearchDataset` содержит frozen `ResearchEpisode`, `OutcomeFact` и явные
`ContinuityProof`. В feature T одновременно должны быть известны listing observation,
ingestion, verified identity и official baseline. `from_sales_data(SalesDataset, T)`
выбирает первый подходящий listed snapshot после того, как provider baseline стал
известен. Baseline, позже пришедший через historical backfill, не переписывает старые
features. Baseline fiat и native ask не делятся друг на друга: FX-anchor features
остаются unknown.

Фиксированная схема classifier features: source/model/backdrop/symbol categories;
log native ask, наблюдаемый возраст listing, number, partial/stale flags; robust
ask discount, source agreement и recent-sale rate пока unknown, если данных для
них нет. `None` сохраняется как явное missing value, без выдуманной числовой замены.
Наблюдаемый возраст не называется настоящим listed_at: Tonnel/Telegram его не дают.

Горизонты: **1h, 6h, 24h, 72h, 7d**.

- Positive: только новый `CONFIRMED_OFFICIAL_SALE` после prediction T, в пределах
  horizon, с prior official baseline и известными observation/ingestion clocks.
- Negative: только source contract, явно подтверждающий непрерывное active состояние
  этого listing от T как минимум до T+horizon. Нужен отдельный contract evidence ID.
- Discrete active snapshots, включая complete scans, не доказывают непрерывность
  между polling. Production bridge всегда создаёт **пустой continuity tuple**:
  нынешние sources такой контракт не подтверждали.
- Historical last-sale claims, owner change, disappearance, transfer и relisting
  сами по себе не являются positive или negative. Ambiguous observations censored
  либо excluded. Противоречивые sale/continuity proofs исключаются.

Для horizon используется одна eligible observation на gift, чтобы повторные polling
не размножали независимые samples. TON/XTR scopes анализируются отдельно. Bool label
говорит о новой официально подтверждённой перепродаже gift; он **не доказывает**
execution наблюдавшегося marketplace listing по его предыдущему ask.

## Хронология и сравнение A/B/C

История делится по feature time: первые 50% train, следующие 25% calibration,
последние 25% validation. В каждом segment должны целиком помещаться target horizon
и фактическая доступность label. Пересекающие boundary intervals purged. Train labels
не могут быть известны только в будущем calibration/validation.

- **A:** CatBoost horizon classifier из существующей pinned зависимости, CPU=1,
  seed=42, 100 bounded iterations, depth=4, без записи training files.
- **B:** прозрачный Kaplan–Meier исследовательский baseline на строго пригодных
  exact first-event и right-censor exposure records.
- **C:** train labeled-sample prevalence baseline.

Calibration — isotonic pooling только на отдельном calibration segment. Для конечной
выборки применяется одинаковое smoothing в evaluation и forecast, чтобы 0/1 samples
не выдавались за установленную абсолютную уверенность. Candidate выбирается на
calibration; отдельный chronological validation используется только как заранее
заданный финальный gate. Его не используют для подгонки parameters.

По умолчанию нужны минимум 500 train labels, 1000 calibration labels и 300 validation
labels; в каждом segment минимум 50 positives и 50 proven negatives. Train feature
span минимум 7 дней, calibration и validation минимум по 2 дня. Publication gates:
не менее 5% улучшения Brier против transparent baseline, лучшая log loss,
ECE <= 0.08, минимум 30 samples в каждом занятом reliability bin.
Это нижние условия, а не обещание обучения через 11 дней: purge полного target
horizon сокращает usable segments, особенно для 72h/7d, и может требовать существенно
более длинной истории. Достаточность определяется фактическими folds и labels.

Рассчитываются Brier, log loss, reliability bins, precision/recall для фиксированного
threshold 0.7, lift against labeled-sample baseline и sale rate по prediction deciles.
Tied predictions не разбиваются искусственно на группы с выдуманным lift.
Эти метрики относятся к **verified labeled subset**, а не ко всему marketplace.
У selective подтверждения и censoring может быть coverage bias.

`sale_probability(...)` публикует число только после SHADOW_VALIDATED gates и при
достаточном support конкретного attribute/source cohort: обе label classes и
числовые features внутри calibration range. Редкий неизвестный cohort или extreme
100000 ask за пределами support даёт `LOW_CONFIDENCE`, probability=null. Это shadow
research forecast, не вероятность гарантированного исполнения или прибыли.

## Survival: чего нельзя утверждать

Последняя сообщённая продажа может быть позднее первой незамеченной перепродажи.
Поэтому новый latest-sale transition не превращается автоматически в точный
first-time-to-exit. Для exact KM event нужен отдельный `first_event_proof_id`.
Production bridge его не выдумывает. Без него event interval-censored и исключён
из точного KM baseline. Right-censor duration требует непрерывного exposure proof,
а не просто повторного active snapshot. Median/P25/P75 возвращаются null, пока
эмпирическая survival curve не пересекла соответствующий уровень.

KM curve даже на синтетических данных помечена EXPERIMENTAL / uncalibrated;
не подтверждённые censoring assumptions не становятся фактом о ликвидности.
Больший survival алгоритм не добавляется ради названия AI.

## Вызовы и безопасность чтения

```python
from app.sales.research import from_sales_data, model_status, run_research

frozen = from_sales_data(sales_dataset, as_of)
status = model_status(frozen, collection_id, currency, as_of)
report = run_research(frozen, collection_id, currency, as_of)  # explicit bounded research
```

`model_status` — только eligibility calculation. Даже когда данных станет достаточно,
GET `/sales/model-status` не тренирует classifier и не сохраняет artifacts. Без
существующего frozen validated artifact production status не объявляется VALIDATED.
`run_research` — отдельный явный вызов; его возвращённый deterministic report можно
сохранить как sanitized derived artifact отдельно от исходной истории. Этот модуль
сам не устанавливает scheduler и не публикует модель автоматически.

Для существующей PostgreSQL есть explicit DB-only runner:

```powershell
.venv\Scripts\python.exe -m app.sales.run --collection-id 5895603153683874485 `
  --currency TON --as-of 2026-10-12T01:03:00Z `
  --output docs/evidence/phase5-5-sale-shadow-research.json
```

Runner читает в `REPEATABLE READ, READ ONLY`, не создаёт adapters и не запускает
collectors. Отчёт сохраняется отдельно от source history. Существующий файл с тем же
содержимым — idempotent retry; другой результат не переписывает artifact. Реальный
запуск на указанном cutoff вернул `INSUFFICIENT_HISTORY`: mature sale labels и
continuity proofs отсутствуют, percentages и validated model не публикуются.

`opportunity_v2` возвращает раздельные components UNDERPRICING, LIQUIDITY,
SALE PROBABILITY, TIME TO EXIT, DATA QUALITY, SOURCE AGREEMENT, MODEL CONFIDENCE,
COSTS. Общий score/expected profit остаётся unavailable до validation формулы;
неизвестные fees не заменяются нулём. PHASE 4 score не меняется.

Предел input — 50 000 facts, max 100 000 при явной policy. Превышение отклоняется
кодом capacity exceeded, а не silent sampling. Эпизоды и facts индексируются по gift,
чтобы labels не требовали квадратичного просмотра всей истории.

## Проверки и первичные источники

`tests/test_sales_research.py` использует deterministic synthetic clocks и данные,
включая 4200 независимых synthetic episodes за 40 дней. На них проверяется настоящий
classifier/calibration/validation pipeline; этот успех **не переносится** на реальный
рынок. Проверяются future leakage, unknown/partial exposure, survival ties/censoring,
baseline rejection, support/outlier gates, currencies и отсутствие mutation.

```powershell
.venv\Scripts\python.exe -m pytest tests/test_sales_research.py -q
.venv\Scripts\ruff.exe check app tests migrations
.venv\Scripts\mypy.exe app --follow-imports=silent
```

Методы исследованы по официальным источникам:
[scikit-learn calibration](https://scikit-learn.org/stable/modules/calibration.html)
описывает независимую calibration sample, reliability curves и риск overfitting
isotonic на малой выборке;
[NIST Kaplan–Meier](https://www.itl.nist.gov/div898/handbook/apr/section2/apr215.htm)
описывает product-limit risk sets;
[NIST censoring](https://www.itl.nist.gov/div898/handbook/apr/section1/apr131.htm)
разделяет exact event, right и interval censoring;
[CatBoost parameters](https://catboost.ai/docs/en/references/training-parameters/common)
подтверждает используемые bounded classifier controls. Новых dependencies нет.
