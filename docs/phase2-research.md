# PHASE 2: проверенные границы Portals и Tonnel

## Итог live проверки, 2026-10-11

**Прямые Portals/Tonnel collectors работают. PHASE 2 закрыта для verified scopes.**
[Фактический smoke и ограничения](phase2-live-smoke.md).

Portals GET https://portal-market.com/api/nfts/search возвращает results/total_count.
Подтверждены native UUID, positive serial, Decimal price, attributes, aware listed_at,
collection filter и offset pagination. Дробная rarity не округляется в integer.
Actual/absent/invalid auth дают listings HTTP 200: read route публичен, валидность
отдельного token по нему не устанавливается. Numeric rate headers 10/9/0 сохранены,
временное окно unknown.

Tonnel POST https://gifts2.tonnel.network/api/pageGifts через httpx получал 403,
в том числе с параметрами скопированного успешного browser query.
Новый bounded transport curl-cffi 0.16.3 с Chrome profile дал HTTP 200.
Прежний extended scope filter дал 400; минимальный filter
price exists, buyer absent, asset TON, gift_name plus price_range=null дал 200.
Это доказательство совместимости транспорта/формы запроса; отдельная причина
server 403 и конкретное лишнее поле filter не установлены.

Открыты первичные авторские источники:
[boostNT Tonnel-API](https://github.com/boostNT/Tonnel-API) описывает curl_cffi,
[tonnelmp marketapi.py](https://raw.githubusercontent.com/bleach-hub/tonnelmp/main/tonnelmp/marketapi.py)
использует curl_cffi с Chrome impersonation. Marketplace SDK не установлен:
его write methods не нужны read-only collector.

### Review новой зависимости

До установки открыты [upstream curl_cffi](https://github.com/lexiforest/curl_cffi),
[официальный AsyncSession quick start](https://curl-cffi.readthedocs.io/en/latest/quick_start.html),
[session source](https://curl-cffi.readthedocs.io/en/latest/_modules/curl_cffi/requests/session.html)
и [PyPI release](https://pypi.org/project/curl-cffi/).
Pin curl-cffi==0.16.3, MIT; Python>=3.10, Windows cp310-abi3 wheel.
Runtime dependencies cffi>=2.0 и certifi>=2024.2.2 разрешены lockfile.
Проверены необходимые request/session/callback options, не весь native libcurl;
это ограниченный compatibility/dependency review, не полный CVE/security audit.

Наш Tonnel transport допускает только exact HTTPS POST /api/pageGifts нужного host.
TLS verify включён; cookies, env proxies, redirects и native retries отключены.
Decoded bytes ограничены callback до buffering oversized response; shared ReadOnlyHTTP
сохраняет Decimal/status/cooldown/timeout policy. Auth остаётся только у Tonnel API.

[403 probe](evidence/phase2-tonnel-probe-20261011T144559679694Z.json),
[200 probe](evidence/phase2-tonnel-curl-probe-20261011T145837433233Z.json),
[400 control](evidence/phase2-tonnel-filter-control-20261011T150858206850Z.json),
[две страницы/repeat и native PostgreSQL](evidence/phase2-tonnel-collector-20261011T150904481187Z.json).

Saved Tonnel auth и пустой auth дают listings list; invalid control вернул HTTP 200,
но non-listing response. HTTP 200 не принимается за успешную schema.
Claims opaque auth не декодируются/не сохраняются; TTL/private permissions unknown.
Tonnel message_post_time в captures отсутствует; future export_at не listing time,
can_transfer_since отдельно от listing timestamp. Numeric rate headers unknown.

Portals public UI Ice Cream #197257 показал 14.99 GRAM. Exact API native UUID
2f7f5677-346b-4116-9d86-5aed13350e0d вернул 14.99.
[UI/API evidence](evidence/phase2-portals-public-price-unit.json),
[controls](evidence/phase2-auth-and-price-controls.json).
Открыты [TON.org](https://www.ton.org/) и [official rename announcement](https://t.me/s/gram):
GRAM — новое имя native TON coin, balances unchanged; conversion/FX нет.
Canonical TON сохраняет прежний ключ того же актива. Price unit теперь подтверждён
live UI и official asset identity, без добавления неразрешённых API endpoints.

Official authenticated Telegram catalogue 151 collections и четыре unique-gift checks
подтверждают Fresh Socks/Lucky Locket Portals и Lucky Locket Tonnel.
[Mapping evidence](evidence/phase2-mappings-20261011T023057915347Z.json).
Последние simultaneous collectors committed 40 Portals, 18 Tonnel и 80 Telegram quotes.
[SQL](evidence/phase2-final-collectors.json). Предыдущий Tonnel отказ не остановил
Portals/Telegram; это отдельное реальное evidence изоляции источников.

Sales/offers/fees/feed latency/full market coverage не подтверждены.
Capabilities sales_history/offers false; snapshots всегда partial.
Ниже сохранён прежний аудит: старые probes и wrapper предположения не заменяют
результаты текущего live smoke.

## Уточнение host, 2026-10-11

Открыт текущий авторский исходник
[aportalsmp other.py](https://raw.githubusercontent.com/bleach-hub/aportalsmp/main/aportalsmp/utils/other.py):
`API_URL = "https://portal-market.com/api/"` — singular. Тот же host виден в
mini app `@portals` после входа пользователя. Текущий
[gifts.py](https://raw.githubusercontent.com/bleach-hub/aportalsmp/main/aportalsmp/gifts.py)
по-прежнему описывает GET `nfts/search`, header Authorization и `results`.
Замена route не подтверждена; прежнее предположение из-за отсутствия имени
в Network скриншоте не является доказательством изменения API.

Авторская [инструкция boostNT](https://github.com/boostNT/Portals-API/blob/main/README.md)
предлагает брать Authorization из любого GET к этому host, где header есть.
Auth остаётся `tma <initData>`. Runtime origin Portals исправлен на
`https://portal-market.com`; allowlist endpoint остаётся GET `/api/nfts/search`.
Само уточнение host основано на публичном исходнике и видимом UI.
Последующие прямые live reads/collectors описаны выше отдельно.

Ниже сохранён аудит 2026-09-24, включая фактический прежний network probe
старого plural host. Сторонние SDK по-прежнему не считаются официальной
спецификацией и не используются как runtime dependencies.

Дата проверки: 24 сентября 2026. Ни один авторизованный marketplace smoke test не выполнен. Ниже различаются наблюдаемый код стороннего клиента и подтверждённый сервером контракт. SDK не устанавливались и не запускались; credentials не использовались. Это инженерная записка для реализации адаптеров, не обещание доступности API.

## Источники и доступ

Открыты upstream исходники: [aportalsmp gifts.py](https://github.com/bleach-hub/aportalsmp/blob/d1daafdb81818a2964dc442e1e96142cee1c8fc8/aportalsmp/gifts.py), [Objects.py](https://github.com/bleach-hub/aportalsmp/blob/d1daafdb81818a2964dc442e1e96142cee1c8fc8/aportalsmp/classes/Objects.py), [offers.py](https://github.com/bleach-hub/aportalsmp/blob/d1daafdb81818a2964dc442e1e96142cee1c8fc8/aportalsmp/offers.py), [старый portalsmp](https://github.com/bleach-hub/portalsmp/blob/77fb2177d70019a2e52bf32ff4b613c2228703f2/portalsmp/portalsapi.py), [tonnelmp marketapi.py](https://github.com/bleach-hub/tonnelmp/blob/68064f70919931a5730948bb06549be15c131486/tonnelmp/marketapi.py). Деревья этих трёх репозиториев просмотрены: отдельных JSON fixtures ответов в них не найдено. Wrapper classes показывают ожидаемые поля, но не доказывают обязательность, тип каждого поля и полноту ответа.

Приоритет отдавался первичным страницам провайдеров: [Tonnel market](https://market.tonnel.network/) возвращает JavaScript оболочку; [документация Tonnel](https://docs.tonnel.network/) описывает другой продукт — privacy pools, не marketplace REST schema. Публичная официальная спецификация нужных методов не установлена. Главная Portals не открылась через web reader. Неофициальные wrappers не становятся официальным контрактом от совпадения URL.

Анонимный минимальный READ probe `POST https://gifts2.tonnel.network/api/pageGifts` с `limit=1`, `page=1`, пустым `user_auth`, `asset=TON` получил **HTTP 403**. Это не доказывает ни обязательность auth, ни неисправность endpoint: причина сервером не установлена. Никаких попыток обхода/impersonation после 403 не было. Анонимный `GET https://portals-market.com/api/collections?limit=1` завершился `HttpRequestException` без HTTP status; live форма данных не подтверждена. Тела ошибок не сохранялись.

## Portals: read-only маршруты

Base URL, используемый wrappers: `https://portals-market.com/api/`. Header `Authorization` содержит `tma <Telegram initData>`. Истечение/обновление token и численный rate limit не подтверждены.

- Каталог: `GET collections?limit=100`, ожидается объект с `collections: []`. Collection fields в Objects.py: `id`, `name`, `short_name`, `photo_url`, `day_volume`, `volume`, `floor_price`, `supply`. Это provider IDs и агрегаты; глобальная полнота каталога не установлена.
- Листинги: `GET nfts/search`, `offset=0`, `limit=20`, `sort_by=price asc` или `listed_at desc`, `status=listed`. В новом aportalsmp фильтр `collection_ids=<provider UUID>`; в старом archived portalsmp — `filter_by_collections=<display name>`. Новый source также передаёт `exclude_bundled=true`, `premarket_status=all|only_premarket|without_premarket`; для обычных collectibles нужен `without_premarket`. Ответ ожидается `{results: [...]}`. Wrapper не доказывает наличие total/cursor.
- Атрибутные фильтры: `filter_by_models`, `filter_by_backdrops`, `filter_by_symbols`; URL encoding нужен параметрам, а не собранным вручную URL. Старый helper преобразует название; это не identity mapping.
- Поля NFT, явно читаемые Objects.py: `id`, `external_collection_number`, `collection_id`, `name`, `price`, `status`, `listed_at`, `unlocks_at`, `attributes` с `type`, `value`, `rarity_per_mille`. Float/default-zero преобразования wrapper нельзя переносить в canonical нормализацию.
- История: `GET market/actions/?offset=0&limit=20&sort_by=listed_at desc&action_types=buy`, ответ `{actions: [...]}`. Типы фильтра: `buy`, `listing`, `price_update`, `offer`. Activity fields: `nft`, `offer_id`, `type`, `amount`, `created_at`. **Стабильный sale event ID не подтверждён**. Вложенный NFT может отражать иное состояние, чем совершённая сделка; нельзя брать его текущую цену вместо event amount.
- Collection offers: `GET collection-offers/{provider collection UUID}/all`, ожидается JSON list; `/top` — один результат (wrapper дополнительно допускает list). Поля CollectionOffer: `id`, `collection_id`, `sender_id`, `amount`, `max_nfts`, `current_nfts`, `status`, `created_at`, `updated_at`, `expires_at`, вложенная `collection`. Это наблюдение предложения, не подтверждение доступного fill, резервирования средств или гарантированной ликвидности. Пагинация и полнота `/all` не доказаны.

`external_collection_number` — серийный номер, несмотря на имя wrapper property `tg_id`. Provider NFT UUID и collection UUID не являются Telegram unique/base ID. `short_name`, display name и media URL сами по себе не доказывают Telegram slug. Объединять источники можно только по подтверждённому mapping, сохраняя evidence reference; до этого item остаётся в namespace источника.

## Tonnel: read-only маршруты

Wrapper использует `https://gifts2.tonnel.network/api/`. POST здесь может быть чтением: безопасность определяется точной allowlist метода и пути, а не только HTTP verb.

- Листинги: `POST pageGifts`. JSON поля: `page` (начиная с 1), `limit` (wrapper заявляет максимум 30, сервером не подтверждено), `ref: 0`, `user_auth: ""` либо initData, `price_range: 0`, `filter` и `sort` **строки JSON**. Для обычного TON scope filter содержит `price: {$exists: true}`, `buyer: {$exists: false}`, `asset: "TON"`, `refunded: {$ne: true}`, `export_at: {$exists: true}` и необязательный `gift_name`. Sort, например, `{"price":1,"gift_id":-1}`. Результат wrapper ожидает как JSON list.
- Доступные поля Gift class: `gift_id`, `gift_num`, `name`, `model`, `backdrop`, `symbol`, `price`, `status`, `asset`, `export_at`, `premarket`, `bundleData`. Фильтр использует `gift_name`, property — `name`: это расхождение нельзя скрывать автоматическим identity fallback. `gift_id` — Tonnel ID; `gift_num` — серийный номер Telegram gift. Telegram slug и base gift ID здесь не подтверждены.
- История: `POST saleHistory`. Body: `authData`, `page=1`, `limit=50`, `type=ALL|SALE|INTERNAL_SALE|BID`, `filter` **объект**, `sort` **объект**, например `{"timestamp":-1,"gift_id":-1}`. Wrapper возвращает JSON без schema. Стабильный event ID, время сделки, currency и семантика финальности не установлены. `BID` нельзя считать продажей.
- Каталожные агрегаты: `POST filterStats`, body `{authData: ...}`. Wrapper raw output не типизирован; pretty вариант использует другой host `gifts3.tonnel.network` и ожидает `{status: "success", data: {...}}` с составными ключами и `floorPrice`, `howMany`. Это не подтверждённый canonical каталог коллекций и не sale tape. Нельзя добавлять другой host в allowlist лишь из-за похожего имени.
- Публичный контракт исполняемых buy offers в проверенном tonnelmp отсутствует. Auction bid history не является таким контрактом.

## Решения для безопасной интеграции

Provider fees, включённость комиссии в `price`, transfer/withdrawal fee, token TTL, requests/sec и SLA обеих площадок **неизвестны**. Не записывать fee=0 и не выводить net proceeds. Для цены хранить Decimal, исходную currency и provenance; не конвертировать XTR/USDT в TON без подтверждённого FX.

Offset/page API не предоставляет атомарного snapshot. Короткая/пустая страница означает только наблюдённый конец выдачи; без надёжного total/version нельзя автоматически закрывать отсутствующие листинги. Malformed page, duplicate IDs, scope mismatch, auth/403/429, timeout или max_pages означают partial. Прежние записи сохраняются, исчезновение не становится sale.

До очищенных авторизованных fixtures и доказанного event identity безопасная заявленная capability — listings в ограниченном явно заданном scope; sales_history и executable offers остаются false. Каталог Tonnel допустимо формировать из явно настроенных, подтверждённых scopes, называя его configured scope, а не live global catalogue. Health `disabled` при отсутствии конфигурации не считать успешным live integration. HTTP 401/403 — прекратить попытки текущего прохода; 429 — соблюдать Retry-After; credentials/session/authData не включать в логи, fixtures и repository.
