# Gift Radar: локальное окно накопления 72 часа

Этот этап оставляет сбор и обучение на текущем компьютере. VPS не используется.
Существующие collectors продолжают писать историю; отчёт читает PostgreSQL и
никогда не создаёт marketplace clients, второй collector, paper orders или модели.

Manifest `.local-runtime/collection-72h-window.json` фиксирует начало, конец,
начальные количества observations/размер БД и контрольные суммы уже накопленной
истории. Сохраняйте этот файл до окончательной проверки: изменение начала окна
превратит отчёт в другой эксперимент.

Текущее окно:

- Начало: **12 октября 2026, 00:57:35 MSK** / `2026-10-11T21:57:35.002808+00:00`.
- Конец: **15 октября 2026, 00:57:35 MSK** / `2026-10-14T21:57:35.002808+00:00`.
- Начальные snapshots: **19 465**; размер БД: **55 719 603 bytes**.

## Запуск отчёта сейчас и после окончания окна

Из `C:\Users\nozi\Documents\giftproject`:

```powershell
.venv\Scripts\python.exe -m app.accumulation_report `
  --window .local-runtime/collection-72h-window.json `
  --output docs/evidence/collection-72h-report.json
```

Команда создаёт JSON и соседний `collection-72h-report.md`. Повторный запуск безопасен:
он заменяет только эти файлы. JSON сохраняется через временный файл и rename, чтобы
вместо предыдущего отчёта не остался недописанный документ. Ошибки сообщаются кодом
класса без connection strings, credentials или содержимого исключений.

До конца окна результат — `COLLECTING / NOT_COMPLETE`. Cutoff равен текущему времени,
а не будущему концу. После конца — `WINDOW_COMPLETE`; cutoff зафиксирован на конце
окна. Это означает только окончание наблюдения, а не достаточность истории или прибыль.
Позже поступившие данные и оценки не подмешиваются задним числом в окончательный as-of.

Необязательный `--diagnostics` добавляет один deterministic as-of tick сигналов и
причин отсева, отдельно от результатов всего окна. Он читает последние 6 часов и
последние известные carry-in observations для проверки stale, не более 6 verified
collections с доступными TON/XTR scopes. Используется действующий предел
`research_max_rows` на scope. Превышение ёмкости даёт `CAPACITY_BLOCKED / unknown`,
длинный запрос — `UNAVAILABLE`, ограничение числа scopes и candidate scan явно
отмечается. История не прореживается молча. Полный backtest и threshold sweep не
запускаются, paper orders не создаются, thresholds не меняются. Intents/fills/exits
для этого tick остаются unknown: аналитический допуск не равен исполнению.

В PostgreSQL применяется `REPEATABLE READ, READ ONLY` и statement timeout 30 секунд.
CLI проверяет оба режима транзакции. Для snapshots действуют одновременно
`observed_at <= cutoff` и `ingested_at <= cutoff`. Для learning — `as_of`, `recorded_at`,
а для оценки дополнительно `target_at <= cutoff`. Raw marketplace responses,
sellers, личные сведения, модельные blobs и credentials в отчёт не входят.

## Как читать результат

- `dataset`: counts по source/currency, прирост по ingestion clock, почасовой рост,
  уникальные наблюдаемые gifts/listings, повторные ключи observation.
- `collectors`: success/partial/error runs, интервалы между началами runs, сохранённые
  complete/partial scans. Run, завершившийся позже cutoff, остаётся unknown на cutoff.
- `dataset.freshness_as_of`: возраст последних известных observations и stale ratio.
  Последняя известная цена не доказывает, что listing всё ещё доступен.
- `learning`: уже записанные mature evaluations относительно persistence baseline;
  macro-average по UTC-часам отдельно для scope/currency/horizon/model. Прогнозы самого
  baseline не являются доказательством улучшения ML. При нулевой ошибке baseline
  относительное улучшение unavailable. Прогнозы без зрелой оценки не учитываются
  как успешные прогнозы.
- `signals_and_paper`: только сохранённые signals, orders, simulated fills и evidence
  research. Старые research artifacts помечены `precedes_collection_window=true`.
  Если нового research в окне нет, причины отсутствия entries за окно — unknown.
  Нулевые stored entries не означают, что рынок не содержал подходящих opportunities.
- `history_integrity`: контроль исходного prefix по count и MD5 полного ряда,
  рассчитанным внутри PostgreSQL. В файл выходят лишь количество и результат сравнения.
- `transaction_truth`: provider polls, distinct last-sale claims, historical/unconfirmed
  claims без подтверждённого нового transition, новые official transitions и owner
  observations. По каждому виду отдельно total as-of и новое ingestion за окно,
  latest event time и latest observation time. Старый sale event, обнаруженный сейчас,
  не становится новой продажей; изменение owner не является sale. Native execution
  price остаётся unknown. RPC counters основаны только на durable pre-invocation
  reservations с обоими clocks: это recorded attempts, а не число успешных RPC.
  Старые вызовы до ledger не восстанавливаются догадкой.

Промежуток без run — наблюдаемый пробел сбора, а не доказательство недоступности
marketplace. Heartbeat collector — mutable current projection: из него нельзя честно
восстановить uptime на историческом cutoff, поэтому исторический heartbeat unavailable.
Размер БД измеряется во время генерации; PostgreSQL не предоставляет исторический
размер на cutoff. При окончательном запуске позже конца окна эта величина может
содержать более поздний рост и явно помечена как такая.

Snapshots включают повторные наблюдения одних и тех же объявлений. Это не продажи,
volume, sales velocity или независимые исходы. Partial scans не описывают полный
рынок. Пропавший listing не превращается в sale. Цены разных currencies не складываются;
fees, FX, фактические fills и реальная прибыль остаются unknown.

## Достаточность истории и следующий вывод

Пороговые условия стратегии и модели не меняются. Существующие research rules требуют
минимум 7 дней на оцениваемый период; learning отдельно требует минимум 7 дней train
и по 2 дня для каждого из двух validation windows, а также достаточное количество
независимых временных buckets и зрелых labels. Три дня сами по себе не удовлетворяют
этим требованиям. Поэтому `INSUFFICIENT_HISTORY` — ожидаемый честный результат.

После 72 часов решение о VPS следует делать по стабильности источников, пропускам,
росту диска и способности компьютера оставаться включённым. Само количество snapshots
или hypothetical ask-proxy PnL не доказывает, что аренда сервера принесёт доход.
Расписание автоматического напоминания настраивается отдельно; этот CLI не обещает
уведомления и не создаёт фоновые процессы.

Проверки отчёта:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_accumulation_report.py `
  tests/test_accumulation_report_repository.py
.venv\Scripts\ruff.exe check app tests migrations
.venv\Scripts\mypy.exe app --follow-imports=silent
```

PostgreSQL integration tests требуют migrated отдельную БД `*_test`, как и остальные
integration tests проекта. Они не должны запускаться параллельно: fixtures очищают
только test database. Live history не очищается.
