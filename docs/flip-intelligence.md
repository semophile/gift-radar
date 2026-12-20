# Gift Radar — Flip Intelligence / execution truth / canonical imagery

Дата аудита: 15 октября 2026. Режим: **PAPER ONLY**.

Финальная проверка: **15 октября 2026, 14:26 MSK**.

## 1. Executive verdict

**FLIP_INTELLIGENCE_CODE_READY_NEEDS_HISTORY**

**TONAPI_VERIFIER_READY** — shadow, без сертификации execution amount.

**LEARNING_ENGINE_READY_NEEDS_HISTORY** — baseline остаётся champion.

Итоговые live-измерения: [sanitized final evidence](evidence/flip-intelligence-final-20261015T112607Z.json).
Этот документ описывает контракт,
включая ограничения, которые нельзя считать работающими прогнозами доходности.

Есть разделённые примитивы flip-аналитики, immutable prospective decisions,
воронка и canonical visual cache. Наличие этих компонентов **не означает**,
что найдена торговая стратегия, превосходящая persistence baseline.

## 2. Existing capabilities discovered

Сохранены существующие Telegram, Portals, Tonnel, оплаченный официальный Getgems
ReadApi, отдельный TONAPI shadow verifier, native PostgreSQL, supervisors,
learning worker, cohort ask forecasts, chronological folds, ablations,
regularized challenger, persistence baseline и paper/backtest.

Getgems features уже участвуют в ask-cohort моделях. Provider history/SOLD и
TONAPI evidence имеют отдельные provenance; это не автоматические sales labels.
Новый scraper или второй marketplace collector не добавлен.

## 3. Confirmed defects fixed

- Отсутствие image fields в очищенных quotes больше не трактуется как отсутствие
  источника изображений. Официальный NFT metadata endpoint подтвердил image.
- Поздние identity/attribute proofs исключены также из manifest решения в T.
- Point reader получает baseline IDs напрямую, без повторного поиска по всей
  истории snapshots. Compact attribute reader возвращает поля из индексного
  lateral lookup, без повторного массового UUID fetch.
- Новый evidence reader использует индексные lateral seeks вместо чтения всех
  повторений identity history для массового `DISTINCT ON`.
- Advisory lock использует актуальный clock после ожидания, чтобы concurrent
  resolver действительно переиспользовал только что сохранённый asset.
- Assessment GET сохраняет Decimal prices как строки; преобразование в float
  не теряет точность native price.
- Для flip comparisons атрибуты обогащаются только у quotes, свежих по прежнему
  правилу 900 секунд. Сами stale quotes сохранены и явно отсекаются. Другие
  callers по умолчанию продолжают получать все исторически необходимые атрибуты.

В первоначальном before-аудите было предварительное предположение
`tonapi_prior_contract_never_supplies_seller`. Оно **не является подтверждённым
дефектом**: downstream `verify` получает counterparties из подходящего purchase
action, после чего отдельно проверяет raw trace. Политика verifier не ослаблялась.

## 4. Components implemented

`app/flip`: canonical inputs, robust evidence tiers, serial/visual descriptors,
active competition, separated economics, versioned decision payload,
DB-only prospective worker и GET read models. `flip_artifacts` — отдельная
append-only таблица с UPDATE/DELETE trigger и индексами по kind/gift/clocks.
Миграция `f1152026a0101` добавляет только эту таблицу и её индексы.

Старые snapshots, mappings, evidence, forecasts и paper history не переписываются.

## 5. Visual / beauty system — audit in requested order

1. В существующих canonical Gift/GiftAttribute/IdentityEvidence нет полноценной
   media/visual таблицы. Canonical identities есть, и используются как proof.
2. Telegram model/symbol attributes содержат Document. Адаптер сохраняет
   document.id в source_id, но не media handle/file reference или backdrop RGB.
   Это потеря metadata в текущем storage contract, а не доказательство
   недоступности изображения. Дополнительный Telegram RPC здесь не нужен.
3. Официальный уже разрешённый Getgems `GET /v1/nft/{address}` вернул HTTP 200,
   success=true, `image`, `imageSizes`, `attributes` для подтверждённого canonical
   gift. Для доказательства выполнен один metadata lookup через существующий
   ReadApi с восстановленным pacing и lock существующего evidence worker.
4. Collection metadata даёт collection image; её нельзя подменять изображением
   конкретного gift. Атрибуты model/backdrop/symbol сохранены отдельно.
5. `docs/evidence/phase5-7-live-sanitized.json` уже содержит 100 item image URLs
   и 100 collection images. Первые 10 item addresses в том старом глобальном
   sample не имели current canonical proof; их не присвоили по display name.
6. Минимальный новый lookup — ровно официальный `/v1/nft/{verified_address}`,
   затем публичный CDN image GET. Он успешно проверен на реальных данных.

**VISUAL_IMAGE_SOURCE_BLOCKED не установлен.**

Архитектура:

`canonical_gift_id → visual_asset(URL + content hash + identity proof)`

`→ visual_descriptor(content hash + feature/decode version) → observations`

- IMAGE_RESOLUTION: официальный metadata endpoint; публичный `i.getgems.io`.
  Только HTTPS, фиксированный host, без query credentials и redirects; API key
  не передаётся CDN. Ограничены bytes, dimensions, formats; animation явно
  требует отдельной frame policy.
- VISUAL_FEATURE_EXTRACTION: Pillow, EXIF-aware RGBA decode, прозрачные pixels
  исключены, размер descriptor sample ≤128×128. HSV histogram 16+8+8, saturation,
  brightness, contrast, dominant hue; нормированный 32D descriptor и cosine NN.
  Это **детерминированный цветовой descriptor, не CLIP/semantic encoder**.
- Model/backdrop hue harmony доступна при отдельных masks. На текущем реальном
  PNG masks отсутствуют: role separation/segmentation обозначены unavailable.
  Нельзя называть глобальную гистограмму точным сравнением цвета модели и фона.
- MARKET-LEARNED_AESTHETIC_PREMIUM: **INSUFFICIENT_HISTORY**, score/premium/confidence
  null. Visual clusters пока NOT_FITTED; цветовая близость не объявляется вкусом
  покупателей, ликвидностью или денежной премией.

В финальном live sample: **13 canonical assets +13 descriptors**. Visual GET —
HTTP 200; nearest-neighbor GET — HTTP 200 и 10 соседей из ограниченного кеша.
As-of до ingestion вернул NOT_RESOLVED_AT_CUTOFF. Это реальные разрешённые
изображения, а не synthetic-only smoke.

Bytes хранятся content-addressed в `.local-runtime/visual-assets`, references и
descriptors — в `flip_artifacts`. Ничего не копируется в каждый market snapshot.
Повторный quote/lookup переиспользует asset и descriptor. Изменение image URL или
metadata revision создаёт новую asset version; изменение bytes/extractor — новую
descriptor version. Advisory locks исключают повторную работу одновременно.
Публичный URL — версионная reference, не обещание вечной неизменности CDN.

Existing Getgems evidence cycle обогащает максимум один gift за цикл через тот же
adapter/client/limiter. Cursor переживает restart и вращается после неудач.
Проверяется последняя identity, включая поздние conflicts. Полное visual coverage
рынка не заявляется. Это самостоятельное enrichment, а не новая продажа/quote.

Основания: [Telegram model document](https://core.telegram.org/constructor/starGiftAttributeModel),
[official Getgems API](https://api.getgems.io/public-api/docs),
[Pillow image decoding / pixel limits](https://pillow.readthedocs.io/en/stable/reference/Image.html).

## 6. Serial / number system

Версионно извлекаются low number, repeated digits, triple/quad, palindrome,
ascending/descending, round, repeated block, alternating patterns. Pattern score
— число описательных flags. Cultural tags задаются отдельно. Desirability,
estimated monetary premium и confidence не выдумываются: INSUFFICIENT_HISTORY.

## 7. Comparable sales / competition

Тиры не смешиваются: A — model+backdrop; B — same model, backdrop distance unknown;
C — совпавший attribute; D — version-compatible visual nearest neighbor;
E — collection fallback. Collection и currency проверяются отдельно.

Provider claims и verified execution prices имеют независимые группы и summaries.
Каждый comparable содержит evidence ID, logical ID, known_at, recency decay,
similarity basis, risk, weight. Weighted median/quantiles/MAD/effective N и число
unique gifts доступны по каждому тиру. Старые события теряют вес, не удаляются.
Экстремальные цены остаются в evidence и получают suspicious_outlier.

Current production reader не сертифицирует execution amount. Следовательно
provider prices не заполняют transaction-based fair-value range.

Competition использует fresh, verified, non-conflicting observed asks с прежним
ограничением source skew. Есть cheaper exact/similar count и ближайшие цены;
partial coverage и отсутствие гарантии исполнения явно обозначены.

## 8. Liquidity / marketplace affinity

По source разделены provider claims, executions, verified prices и transfers.
Counts не являются sales velocity или полной рыночной ликвидностью.
Liquidity score, best exit market, empirical affinity, sale probability,
holding-time forecasts и trend premium пока unknown/INSUFFICIENT_HISTORY.
WATCH не получается принудительно через unknown liquidity/economics gate.

## 9. TONAPI / wash risk

Verifier остаётся shadow; transfer/action/attached TON value не превращаются в
execution price. Timeout/429/unavailable не становятся sale=false. Текущие
обнаруженные transfers не дают достаточную историческую seller/buyer цепочку.

Wash heuristic отделена: repeated counterparties, reverse ownership loop,
rapid recurrence. Есть reasons и версия. Unknown history остаётся unknown;
score — доля наблюдённых flags, не вероятность мошенничества и не обвинение.
Sale-contract sender не выдаётся за seller wallet. Полные 3+ wallet cycles,
external wallet clustering и надёжная оценка организованного wash trading пока
не реализованы; это PARTIAL risk diagnostics.

## 10. Paper / rejection funnel

Каждый рассмотренный prospective candidate сохраняется, включая SKIP и input
unavailable. Воронка: DISCOVERED → IDENTITY → FRESH → OUTLIER → COMPARABLES →
COMPETITION → LIQUIDITY → WASH → ECONOMICS → SCORE → PAPER_ENTRY/REJECTED.
Downstream not_reached отделён от fail/unknown; errors не являются negative labels.

Worker рассматривает ограниченную вращающуюся выборку до 20 listing IDs за
300 секунд; это **не вся рыночная воронка**, и coverage явно BOUNDED_ROTATING_SAMPLE.
Последний cursor и цикл читаются из append-only artifacts после restart.
Будущие ask outcomes добавляются отдельно через 24h+freshness grace; решение
не изменяется. Нет observation → CENSORED_UNKNOWN, а не проигрыш/непродажа.
Ask outcome/gross proxy change не называются исполненным paper trade или PnL.
Existing simulation fill policy остаётся самостоятельной и неизменной.

Live: сохранено **80 decisions за 4 цикла**. Последний цикл — 20 рассмотренных,
20 сохранённых, errors=0, все 20 SKIP/QUOTE_STALE, paper entries=0. Первый цикл
под тестовой нагрузкой имел 5 INPUT_UNAVAILABLE; они сохранены как unknown,
не как отрицательные market labels. Другие причины: stale/недостаточная liquidity.

Actual fees/FX/net edge неизвестны. Hypothetical fee assumptions, если заданы,
имеют отдельную версию и поля. Exit quantiles — ask hypotheses, не прогноз
гарантированной продажи. LIVE_BUY и marketplace mutation путей нет.

## 11. Learning integrity / persistence

Сохранены min train/validation durations, independent ticks, folds, purge,
5% improvement requirement и остальные promotion gates. Счётчик Trained не
измеряет интеллект. Validated=0 нельзя исправлять снижением требований.

В frozen 72h отчёте paired weighted TON log-MAE модели была хуже persistence
примерно на 11.4%/11.7%/46.9% для 1h/6h/24h. Это результат конкретного окна,
не утверждение о текущем будущем качестве. Baseline остаётся champion, пока
новые независимые результаты не докажут улучшение.

Color descriptors доступны в отдельном causal feature store/read model.
Текущая cohort ask ML **не объявляется обученной эстетической моделью** и не
получает fabricated visual price labels. Подключение learned premium допускается
только после достаточных verified chronological outcomes и baseline evaluation.
Изменение reader code меняет существующий code digest; старые model manifests
не переписываются и не переименовываются в новую архитектуру.

## 12. Performance / database impact / API

До исправлений реальные запросы нового reader и compact attribute fetch могли
превышать 5s statement limit. Измеренный контекст другой коллекции после исправления:
  2,849 quotes +131 evidence за 1.56s; под конкурирующей тестовой нагрузкой были
также 5s timeouts. Это не обещание SLA для всех collections. Итоговые отдельные
замеры сохраняются в evidence; общий API budget/row caps не повышались.

После завершения полной тестовой нагрузки: coverage status 2.64s,
identity status 1.49s, dataset growth 1.12s, все HTTP 200.
[Отдельный latency report](evidence/flip-read-latency-20261015T112423Z.json).
Финальный live assessment — HTTP 200 за 0.30s, price передан Decimal string.
Средний сохранённый decision payload в sample 80 записей — 8,956 bytes,
максимальный — 41,584 bytes; bytes изображения в decisions отсутствуют.

Миграция additive; история production не сброшена. SQL error возвращает explicit
503/unknown. Monitor использует лёгкий precomputed `/flip/status`, а не live
training/полный analytics scan.

GET API на существующем learning service, port 8001:

- `/flip/status`, `/flip/decisions`, `/flip/decisions/{id}`;
- `/flip/evaluate/{listing_id}?as_of=...`;
- `/flip/visual/{canonical_gift_id}?as_of=...`;
- `/flip/visual/{canonical_gift_id}/neighbors?as_of=...`.

GET не запускает marketplace IO, training или запись. Budgets, allocation,
автозапуск и PostgreSQL/Docker settings не меняются. Collector не дублируется.

## 13. Tests

Финальные результаты:

- Полный `pytest -q -x`: **1368 passed, 1 skipped**, 678.21s.
- Дополнительные PostgreSQL worker/outcome tests: **2 passed**, 8.15s.
- Дополнительный PostgreSQL Decimal/zero-mutation API test: **1 passed**, 1.54s.
- Focused flip suite: **32 passed**, 25.04s; включена в полный прогон.
- Всего новых native PostgreSQL checks: **10**. Все PASS.
- `ruff check app tests migrations`: **PASS**.
- `mypy app --follow-imports=silent`: **PASS, 106 source files**.
- PowerShell **5.1** parsing/ASCII/formatter/mock и full live monitor smoke: **PASS**.

Единственный skip — optional Redis service, недоступный локально; отдельный
PostgreSQL-only lifecycle проверен. Kurigram выдаёт существующий DeprecationWarning
о текущем event loop; это не failure.

Существующие supervisors 10844/11080 сохранены. Collector API перезагружен один
раз; learning/read API — при подключении слоя и затем для Decimal serialization.
Дубликатов collectors/API нет. PostgreSQL process 3116 не перезапускался.
Видимый monitor: один PowerShell process, окно Gift Radar - Live Monitor.
Autostart scripts/tasks не изменены. Telegram budget 400 RPC/h и allocation
2/1/5 совпали с before; все значения полей LearningPolicy также совпали.
`.env` остаётся gitignored. Добавлены только paper-research/image-enrichment flags.

Подробные результаты — в final evidence JSON.
Проверяются реальный PostgreSQL, immutable triggers, concurrent cache dedupe,
as-of image/identity/attributes, late conflict, extreme price, provider/execution
separation, recency, serial, visual version compatibility, fees и zero-mutation GET.
Первый полный прогон: 1364 passed, 1 failed (старый migration-head assertion),
1 skipped. Assertion обновлён к новой additive миграции; финальный прогон обязателен.

## 14. History-dependent limits and required answers

Нужны независимые ticks и несколько рыночных режимов; verified priced executions;
достаточные matched visual/serial cohorts; mature 24h outcomes; подтверждённые
holding times и fees. 72h и миллионы повторных observations сами по себе этого
не обеспечивают. Не добавлять новые модели ради увеличения Trained.

| № | Ответ |
|---|---|
| 1 Future information in historical decisions? | NO — оба knowledge clocks, late proofs и visual versions gated. |
| 2 SOLD automatically confirmed execution? | NO. |
| 3 TONAPI timeout becomes sale=false? | NO. |
| 4 Rarity separate from desirability? | YES. |
| 5 Visual/color similarity without hardcoded money premium? | YES; role-specific harmony требует masks. |
| 6 Market-learned aesthetic premium? | INSUFFICIENT_HISTORY; не обучен/не валидирован. |
| 7 Serial patterns separate from money premium? | YES. |
| 8 Visually similar gifts retrievable? | YES, bounded color-descriptor NN; не semantic CLIP. |
| 9 Active cheaper competition? | YES, fresh verified observed asks; partial coverage. |
| 10 Recency/evidence/similarity weights? | YES, раздельно по тиру и evidence class. |
| 11 Reasoned wash-risk? | PARTIAL; sparse counterparty history остаётся unknown. |
| 12 Marketplace affinity? | INSUFFICIENT_HISTORY; отдельные counts, без preferred exit market. |
| 13 Complete prospective rejection funnel? | YES для рассмотренных candidates; NO для всего рынка. |
| 14 Future decisions immutable? | YES; outcomes отдельно append-only. |
| 15 Fee-aware exit scenarios? | PARTIAL — hypothetical costs; actual fees/hold/FX unknown. |
| 16 Models can fail persistence without promotion? | YES. |
| 17 Any validation threshold lowered? | NO. |
| 18 Live trading enabled? | NO. |
