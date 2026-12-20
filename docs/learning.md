# Gift Radar: автоматическое обучение по наблюдаемым объявлениям

Добавлен самостоятельный обучающий контур поверх PHASE 0–5. Existing collectors,
marketplace adapters, scheduler, credentials и их автозапуск сохранены.
Обучение работает в отдельном процессе, читает PostgreSQL и добавляет только
производные artifacts. Торговый режим остаётся `paper`.

## Что именно система учится предсказывать

Target — будущая robust median наблюдаемых ask по verified collection/attribute
cohort через 1, 6 и 24 часа. Для каждого уникального gift используется минимальный
наблюдаемый ask; валюты TON и XTR разделены. Collection, model, backdrop, symbol
и сочетание трёх attributes образуют отдельные cohorts с минимум тремя gifts.

CatBoost 1.2.10 на CPU обучает MultiQuantile regression для логарифма изменения
ask median: quantiles 0.1/0.5/0.9. Признаки включают текущую robust median/IQR,
размер comparable sample, rarity, attributes, freshness, разницу времени sources,
partial scan, source coverage/shares и относительные asks каждого источника.
Extremal asks маркируются evidence IDs; исходные observations не удаляются.
Конфликт атрибутов одного gift между sources исключает его из обучения с diagnostic.

Это прогноз ask proxy, не будущей цены сделки, вероятности продажи или прибыли.
Sales history/offers не подтверждены. Исчезновение listing не создаёт sale label.
Fees, FX, execution, realized profit и sales prediction quality остаются unknown.
Состав доступного cohort может меняться; прогноз не означает переоценку того же
самого неизменного набора gifts. Малые, stale или конфликтные cohorts unavailable.

## Цикл обучения и проверка качества

1. Каждый час сохраняется один immutable forecast на scope/horizon/cohort.
   До появления модели используется persistence baseline: текущая ask median.
2. После target timestamp worker восстанавливает данные строго as-of target:
   observed_at и ingested_at должны быть <= target. Нужен новый collector run
   и действительно последующее наблюдение; carried quotes сами по себе не label.
3. Evaluation сохраняет ошибку, попадание в band и evidence. Недоступный будущий
   cohort записывается как unavailable и учитывается в отчётах, а не как продажа.
4. Раз в шесть часов worker обучает новую версию на доступных зрелых forecast/outcome
   pairs последних 21 дня. В начале используется bounded bootstrap из двух дней
   snapshots. Для live pairs сохраняются исходные features и фактическое время
   записи label; сегодняшние данные не переписывают прошлый прогноз.
5. Обучающая история делится хронологически: expanding train и два последующих
   validation окна. Training labels должны стать доступны строго до начала
   validation; незрелые/перекрывающие границу labels purged. Новая модель применяется
   только после её фактической публикации.
6. Ошибки сравниваются с baseline. При устаревшей модели, неизвестном cohort,
   несовместимости или ухудшении live качества используется baseline.

Статусы моделей:

| Статус | Значение |
| --- | --- |
| INSUFFICIENT_HISTORY | Нет 20 зрелых примеров, 6 временных buckets или вариации признаков; model не обучена. |
| EXPERIMENTAL | Модель обучена, но проверочной истории недостаточно; только shadow, confidence cap 0.15. |
| REJECTED | Достаточная validation история есть, но quality gates не пройдены. |
| SHADOW_VALIDATED | Оба chronological validation окна прошли фиксированные gates; всё ещё shadow/paper. |

Для SHADOW_VALIDATED в каждом fold нужны минимум 200 train/50 validation rows,
100 train/24 validation hourly buckets, 7 дней train span и 2 дня validation span.
Оба окна должны улучшить log-MAE минимум на 5% относительно persistence baseline,
улучшить pinball loss и показать empirical interval coverage >= 70%.
Сотни overlapping cohorts внутри часа не увеличивают число временных buckets.
Bucket count не является доказательством статистической независимости: соседние
окна/24-hour labels могут коррелировать. Gates не гарантируют перенос на новый режим рынка.

Quantile band экспериментальной модели не выдаётся за calibrated probability.
Baseline band — текущие cross-sectional quantiles, не доказанный temporal interval.
Оценки conditional on availability; unavailable outcome count показан отдельно.
Live drift сравнивает ошибки с baseline по минимум 24 различным часовым buckets
того же model/scope/horizon; ухудшение более чем в 1.25 раза включает fallback.
Модель никогда автоматически не меняет thresholds PHASE 4–5 и не создаёт orders.
Неизменившиеся цены — допустимые labels. Они не обрушивают training; модель
с нулевыми изменениями не может пройти gate улучшения против идеального baseline.

При короткой истории правильный статус — INSUFFICIENT_HISTORY. Разумный первый
план накопления — 2–3 недели непрерывных наблюдений; default lookback 21 день.
Календарный срок не гарантирует прохождение gates: важны mature labels, coverage,
freshness и качество относительно baseline. Подгонка thresholds ради результата отсутствует.

## Запуск и API

Сервис установлен в current-user Startup как `Gift Radar Learning.lnk` и работает
на `127.0.0.1:8001`. Existing collector/API продолжает работать на порту 8000.
Новый сервис не создаёт collectors, не обращается к marketplaces, не запускает
PostgreSQL и не требует администратора. Во время sleep/offline сбор/обучение
не выполняются; постоянный host пока не создан.

```powershell
# Для новой установки; уже применено на этой машине:
uv sync
uv run alembic upgrade head
& .\scripts\enable-learning.ps1

Invoke-RestMethod 'http://127.0.0.1:8001/health'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/status'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/dashboard'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/models?limit=100'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/forecasts?limit=100'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/evaluations?limit=100'
Invoke-RestMethod 'http://127.0.0.1:8001/learning/metrics'

# Остановка только обучения; collectors, monitor, PostgreSQL и история сохраняются:
& .\scripts\disable-learning.ps1
```

Models/forecasts/evaluations поддерживают aware `as_of`, `collection_id`,
`currency=TON|XTR`, `horizon_seconds` и `limit<=100`. Model detail:
`/learning/models/{uuid}`. GET ничего не обучает и не записывает.
As-of чтение ограничивает одновременно artifact as_of и recorded_at.
API не возвращает model JSON, но показывает hash, version, folds, reasons/evidence.
Lists ограничены и явно показывают may_have_more; dashboard содержит последние
24 model reports, подробный список можно фильтровать по scope.

`/learning/metrics` показывает matured available/unavailable counts,
число часовых buckets с labels, macro log-MAE, baseline log-MAE, pinball и
эмпирическое попадание в interval. Усреднение идёт по часовым buckets внутри
model/collection/currency/horizon, без смешивания TON/XTR и без PnL.
Это read API dashboard; отдельного web frontend нет.

Visible `watch.ps1` показывает состояние learning worker и число
EXPERIMENTAL/SHADOW_VALIDATED scopes. Collector status продолжает обновляться
даже при недоступности learning API. Обновление monitor — 30 секунд.

Настройки нового сервиса (credentials не нужны):

| Env | Default | Значение |
| --- | --- | --- |
| LEARNING_POLL_SECONDS | 60 | Проверка зрелых прогнозов/heartbeat. |
| LEARNING_FORECAST_SECONDS | 3600 | Интервал идемпотентных forecast buckets. |
| LEARNING_TRAIN_SECONDS | 21600 | Частота проверки новой версии модели. |
| LEARNING_MAX_HISTORY_ROWS | 200000 | Лимит raw facts для одного bounded read. |

Supervisor устанавливает LEARNING_ENABLED=true и COLLECTORS_ENABLED=false только
в своём процессе; `.env` не переписывает. Model policy и gates версионируются
в artifact. Fixed sampling/quality buckets по умолчанию остаются часовыми.
Capacity refusal явно виден в scope status; скрытого sampling/удаления истории нет.

## Хранение и устойчивость

Migration `a1062026a0601` добавляет только `learning_artifacts`, append-only
trigger и indexes. Models/forecasts/evaluations/worker events сохраняются с UUID,
scope, horizon, as_of/target_at/recorded_at и canonical JSON. JSON model имеет
SHA-256, без pickle; library version проверяется перед inference.

Learning worker имеет свой PostgreSQL advisory lock 719306010; derived writes
используют отдельный lock 719306011. Collector locks не затрагиваются.
Forecast IDs зависят от scope/horizon/time bucket/cohort, evaluation ID — от
forecast ID. Exact retry не создаёт дубли и не меняет исходный recorded_at.
Restart продолжает pending evaluations из БД. Ошибка scope не отменяет остальные.
Long-running forecasts читают только нужные as-of attributes вместо всей повторной
attribute history; накопленные facts сохраняются. Retraining использует компактные
замороженные forecast/outcome pairs, а не постоянно расширяющийся raw dump.

Autostart supervisor имеет отдельный workspace mutex и восстанавливает завершившийся
learning process. Windows venv launcher/interpreter различаются в metadata;
disable проверяет PID, start time и ownership перед остановкой. Logs содержат
безопасные codes, не credentials/request payloads.

Проверки: actual CatBoost training/JSON roundtrip, deterministic runs, future
leakage, publication clock, delayed ingestion/identity proof, outliers, partial/stale
and missing sources, independent buckets, baseline gates, matured feedback;
PostgreSQL append-only/idempotency/as-of/frozen pairs/compact-reader equivalence
и read-only API. Real smoke и результаты — [learning-live-smoke.json](evidence/learning-live-smoke.json).

Live smoke дополнительно записал один явно помеченный baseline forecast на 300
секунд по 80 verified gifts одной TON collection. Default horizons остались
1/6/24 часа. Worker автоматически сохранил available evaluation по последующим
реальным данным; evidence проверяет обе clock границы и новый collector run.
Это проверка обратной связи, а не out-of-sample доказательство predictive skill.

Официальные источники выбора библиотеки:
[MultiQuantile objectives](https://catboost.ai/docs/en/concepts/loss-functions-regression),
[categorical Pool/fit](https://catboost.ai/docs/en/concepts/python-reference_catboostregressor_fit),
[JSON model export](https://catboost.ai/docs/en/concepts/python-reference_catboostregressor_save_model).
Выбор алгоритма соответствует текущим табличным ask observations; заявления
«лучший алгоритм» или «доказанная торговая доходность» здесь нет.
