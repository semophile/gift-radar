# Fragment: локальная read-only проверка, 12 октября 2026

**Публичный HTML Fragment доступен с текущего компьютера. Готовность самостоятельного collector пока не подтверждена.** Проверка не меняет Telegram/Portals/Tonnel, scheduler, mappings или историю. Выполнено пять публичных GET без авторизации, cookies, wallet, proxy, обхода challenge и записи исходного HTML. Evidence: [fragment-readiness-2026-10-12.json](evidence/fragment-readiness-2026-10-12.json).

## Что проверено фактически

В 00:55–00:57 Europe/Moscow `urllib` на Windows получил HTTP 200 `text/html` для [главной страницы](https://fragment.com/), [каталога gifts](https://fragment.com/gifts) и одной [публичной карточки](https://fragment.com/gift/plushpepe-1821). Web fetch того же каталога вернул 403. Это различие клиентов, а не доказательство постоянной блокировки Fragment на компьютере.

У каталога обнаружены 60 элементов `tm-grid-item`, 60 элементов цены `tm-value` с `icon-ton`, ссылки `/gift/...`. В очищенную evidence включены только gift paths, исходные строки отображаемой цены и структура markup трёх карточек. Имена владельцев, wallet addresses, media URLs, cookies, session/CSRF/nonce и весь исходный HTML не сохранены.

У всех трёх карточек есть CSS `tm-status-unavail`. **Такие строки цены нельзя использовать как доступные asks или подтверждённые продажи.** Семантика отображаемой цены и separator conventions ещё не проверена; цена сохранена строкой, Decimal не вычислен. Gift URL — идентификатор страницы подарка, а не доказанный ID listing или сделки. На проверенной detail page ссылки `t.me/nft/...` среди anchors не обнаружены; это не доказывает их отсутствие во всех страницах.

Есть атрибут `data-next-offset`, параметры ссылок `sort`/`filter`; переход на следующую страницу не выполнялся. Значения opaque pagination tokens не сохранялись. Полнота каталога, устойчивость сортировки, API contract, timestamps/listed_at, source listing IDs и rate-limit contract неизвестны. В ответах проб не обнаружены Retry-After/rate-limit headers; отсутствие этих headers не означает отсутствие лимитов.

| Проверка | Статус |
|---|---|
| Public HTML с текущего компьютера | PASS, на момент проб |
| Catalog markup + sanitized whitelist fixture | PASS |
| Доступные asks и price semantics | UNKNOWN |
| Verified Telegram ↔ Fragment mappings | UNKNOWN; добавлено 0 |
| Stable listing/API/pagination contract | UNVERIFIED |
| Полная история сделок / offers | UNCONFIRMED |
| Новый работающий Fragment collector | DISABLED; не добавлялся |

## Что даёт Telegram ValueInfo

Официальный [getUniqueStarGiftValueInfo](https://core.telegram.org/method/payments.getUniqueStarGiftValueInfo) принимает slug collectible gift; метод доступен пользовательским аккаунтам. [Конструктор ответа](https://core.telegram.org/constructor/payments.uniqueStarGiftValueInfo) описывает provider estimate `value`, `value_is_average`, initial purchase facts, необязательные last resale facts, floor/average, Telegram/Fragment listed counts и Fragment catalog URL.

Денежные поля представлены в минимальных единицах указанной локализованной ISO 4217 фиатной валюты. Это не TON/XTR и не основание для собственного FX. `average_price` — reported average sale price без раскрытого окна/выборки; `value` — provider estimate. Их нельзя выдавать за наши robust valuation, VWAP или измеренный volume. `last_sale_on_fragment` описывает площадку последней продажи, а не полный market feed. Отсутствующие optional facts остаются unknown.

Повторные ValueInfo polls должны сохранять observations отдельно от deduplicated reported last-sale facts. Одно и то же сообщение о продаже не создаёт новую продажу при каждом опросе. Изменение фиатной суммы/валюты требует сохранения ревизии, а не автоматического увеличения sale count. Без transaction ID и полного trade tape промежуточные продажи и коллизии времени остаются неизвестными. Sales-history capability не становится true только из-за наличия last-sale facts.

## Identity и blockchain

Telegram [starGiftUnique](https://core.telegram.org/constructor/starGiftUnique) содержит canonical `id`, `gift_id`, `slug`, `num`; для экспортированного NFT optional `gift_address` обозначает адрес NFT, отдельный от owner address. Проверенный Telegram ответ с таким адресом может стать evidence для связи с on-chain NFT. Display name и похожие URL сами по себе mapping не подтверждают.

[TON TEP-62](https://github.com/ton-blockchain/TEPs/blob/master/text/0062-nft-standard.md) задаёт item/collection addresses, get-methods и ownership transfers. **Transfer не равен sale**: для классификации сделки нужны дополнительно подтверждённые sale/auction contract semantics, успешное исполнение и связь платежа с NFT. NFT collection index нельзя автоматически считать Telegram `num`. В этом исследовании on-chain запросы и новые mappings не выполнялись.

## Безопасный следующий шаг

Сначала накапливать ValueInfo для уже verified Telegram gifts, сохраняя `observed_at`, `ingested_at`, provider provenance и missing flags. Fragment `fragment_listed_url` рассматривать как ссылку-кандидат; внешние URL требуют отдельного host/path allowlist и не должны исполняться автоматически.

Перед новым Fragment adapter отдельно подтвердить на публичных доступных карточках статусы цены, Decimal/currency, gift identity, устойчивые listing IDs, pagination и freshness. HTTP scans остаются partial, пока полнота не доказана. Для 72-часового локального эксперимента достаточно текущих collectors и отдельного ValueInfo; Fragment не объявлен четвёртым работающим источником. Unknown sales/fees/FX не подменяются нулём или эвристикой.

## Повторная проверка 12 октября, 13:15 Europe/Moscow

Добавлен отдельный `app/adapters/fragment.py::FragmentResearchProbe`: публичный read-only наблюдатель доступности и структуры каталога. Это исследовательский источник, не canonical marketplace adapter. Он не создаёт listings, sales, mappings или обучающие price labels. Метод `observe()` выполняет только literal GET `https://fragment.com/gifts`, не принимает произвольных URL, не следует redirects, не использует авторизацию, очищает cookies перед и после каждого запроса. Размер ответа ограничен 2 MB; default интервал 1 час, минимум 1 секунда; параллельные вызовы сериализованы. Ошибки сохраняются безопасными status codes без upstream body.

Фактический повторный smoke: `urllib` получил 403 для `/gifts`, `/about`, `/gift/plushpepe-1821`; `httpx` с `trust_env=False` получил 200 text/html для каталога. В очищенной [evidence](evidence/fragment-reprobe-2026-10-12.json) — 60 публичных gift paths и 60 `tm-status-unavail`, pagination_present=true. Карточки содержали query `collection=all`; query полностью отбрасывается, opaque pagination tokens не сохраняются. Ни заголовки, ни владельцы, адреса, HTML, display prices не сохраняются.

Различие HTTP клиентов не трактуется как доказательство причин блокировки. Обхода challenge, proxy, cookies, browser session и wallet не было. Основные ограничения не изменились: доступные fixed-price asks не подтверждены, listing/execution ID отсутствует, семантика цены unavailable неизвестна, полнота и pagination contract не доказаны. Поэтому `identity_verified`, `listings_verified`, `sales_verified`, `prices_usable`, `complete` всегда false. URL страницы является только public identity candidate, не verified Telegram mapping.

Безопасная runtime интеграция: один `FragmentResearchProbe` внутри существующего supervisor/API lifespan, один независимый hourly research task, `await observe()` и `safe_dict()` в отдельную append-only provenance запись/health state. Не регистрировать в обычных collectors без нового подтверждённого контракта. GET health/status должен возвращать сохранённое состояние, не выполнять probe на каждый запрос. На shutdown `close()`. После рестарта следующий interval следует брать из timestamp последней persisted observation, чтобы не увеличивать poll rate перезапусками. Parent coordinator отвечает за persistence/runtime integration.

Официальные источники повторно открыты: [Telegram starGiftUnique](https://core.telegram.org/constructor/starGiftUnique) даёт canonical slug/id/num и отдельный optional NFT gift_address; [TON TEP-62](https://github.com/ton-blockchain/TEPs/blob/master/text/0062-nft-standard.md) описывает ownership transfer и не доказывает sale/цену исполнения. Fragment `/about` через web fetch 403; отсутствующую документацию не подменяем сторонним parser contract.

Проверки: `pytest tests/test_fragment.py -q` — 8 PASS; Ruff и Mypy для новых файлов PASS. Synthetic tests подтверждают отсутствие claims при unavailable HTML, блокировках/редиректах/сетевых ошибках; secrets из body/headers не попадают в observation, повторный вызов использует cache.

### Уточнение: доступные historical sold claims

После browser/detail проверки уточнено: CSS `tm-status-unavail` сам по себе не означает отсутствия полезной исторической информации. В каталоге label **Sold**. Detail `/gift/plushpepe-1821` содержит явную таблицу **Sale Price**, **88,888 TON**, **Purchased on** с machine datetime `2026-02-05T14:41:27+00:00`. Это публичное сообщение Fragment о прошлой продаже, не доступный ask и не проверенное on-chain исполнение конкретного listing. Ранее приведённое ограничение про неизвестную семантику относится к catalog-only цене; explicit detail Sale Price теперь отдельно сохраняется как reported historical claim.

Probe расширен максимум двумя detail GET из наблюдаемых regex-allowlisted путей за один hourly run, с паузой не менее секунды, без query/redirects/auth/cookies. Parser требует одновременно header Sold, explicit Sale Price first column и icon-ton. Decimal separator проверяется; event time берётся только из timezone-aware machine datetime и не может быть позже observed_at. Ownership History Transferred сохраняется только count, никогда как sale. Public slug остаётся source_subject candidate: отсутствие exact canonical evidence означает identity_verified=false, canonical_gift_id=null; receipt/native execution confirmation false. Никаких owners/wallets не сохраняется. Public attributes пока не извлекаются: для начала используются только строго проверенные поля.

Live evidence обновлена: две historical claims, 60 catalog paths. Очищенная fixture `tests/fixtures/live/fragment-historical-claims.json` не содержит HTML или персональных полей. Runtime persistence должен хранить claims отдельно от OfficialSaleEvidence; повторный poll не должен увеличивать deduplicated historical-sale count. Для решения в T обязательно учитывать и persisted ingested_at, и claim observed_at. Эти claims не годятся как learning labels до подтверждения mapping; наличие machine event datetime не разрешает future leakage.

Новые проверки: 14 PASS; явный historical price, неподтверждённая identity/execution, transfer!=sale, wrong price label rejection, future/timezone-less event unknown, privacy. Ruff/Mypy PASS.

### Уточнение: For sale catalog source quote proxies

Browser подтвердил реальный URL UI filter `https://fragment.com/gifts?filter=sale`. Probe теперь выполняет максимум четыре GET за один hourly run: основной каталог, exact `filter=sale`, максимум две detail страницы **всего**. Detail selection вращается по UTC hourly bucket, а не всегда опрашивает первые два gifts. Интервал между запросами не менее секунды; все остальные safety границы сохранены.

Последний live probe получил 60 public quote proxies с exact видимым `tm-grid-item-status` **For sale** и TON `tm-grid-item-value`; первые `/gift/snakebox-43343`, `/gift/lunarsnake-5364`, `/gift/lunarsnake-72234` показывают 4 TON. Hidden auction messages и inputs не используются. Sold/Unavailable/On auction cards не являются For sale quotes. `source_subject` — gift page path, **не source listing ID**. Quote schema содержит `reported_ask_proxy`, `currency=TON`, `observed_at`, `basis=public_source_quote_proxy`; `listing_id=null`, `canonical_gift_id=null`, `identity_verified=false`, `purchase_available_verified=false`, `execution_confirmed=false`, `learning_label_eligible=false`. Публичный ask proxy полезен для изучения отдельного Fragment источника, но без mapping не участвует в canonical cross-market comparisons и training labels.

Observation final status — `PUBLIC_OBSERVATIONS_UNVERIFIED_IDENTITY`; `historical_claims` и `source_quote_proxies` разделены. `prices_usable=false` означает непригодность для canonical verified valuation, не отсутствие публичных display quotes. Runtime persistence должен сохранять ingestion clock отдельно, GET endpoints читать только накопленное состояние. Санитизированная fixture включает только две historical claims и первые три public quotes. Tests: 18 PASS, Ruff/Mypy PASS.
