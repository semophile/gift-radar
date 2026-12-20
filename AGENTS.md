# GIFT RADAR — правила репозитория

- Текущий scope: PHASE 0–5, read-only data accumulation, analytics, signals, calibration research и paper/backtest simulation. `APP_MODE=paper`; не добавлять реальные buy/sell/offer/listing/transfer/wallet execution без отдельного задания. Paper fills всегда hypothetical; unknown fees/FX не заменять нулём.
- Marketplace-specific transport и raw types находятся только в `app/adapters/`; canonical models — `app/domain.py`, persistence — `app/repository.py`. Будущая analytics не зависит от конкретного marketplace.
- История append-oriented. Latest projections отделены от snapshots. Исчезновение listing — `missing_unconfirmed`, никогда автоматически sale. Partial scan не закрывает отсутствующие records.
- Display name не identity. Сохранять source aliases и подтверждённый Telegram slug/ID; conflicts отвергать. Decimal и отдельная currency обязательны; XTR не переводить в TON без доказанного FX.
- Cross-market collection+number допускается только с проверенным mapping и evidence. HTTP market snapshots всегда partial до доказанного контракта полноты. Source UUID/serial не выдавать за Telegram unique ID. HTTP endpoints строго allowlisted; source details — `docs/phase2.md` и `docs/phase2-research.md`.
- Для решения в T использовать только observed_at<=T и ingested_at<=T; source event time сам по себе недостаточен.
- Не коммитить credentials, sessions, initData/authData, cookies, private keys, dumps. Логировать безопасные error codes, не exception body или request payload. Fixtures синтетические либо очищенные.
- При schema change добавить Alembic migration. Проверять релевантные unit/fixture tests; persistence изменения — на PostgreSQL integration tests. Запуск/команды — README. Не заявлять live integration без фактического smoke test.
- Навигация: `docs/architecture.md` — границы; `database.md` — схема/as-of; `collectors.md` — source contracts; `research.md` — аудит API; `analytics.md` — формулы будущих фаз; `security.md` — credentials/access; `roadmap.md` — scope.
- Не добавлять frontend, ML, Celery или execution в PHASE 0–2. Новые библиотеки сначала исследовать по первичным источникам; пользовательские явные инструкции имеют приоритет.
