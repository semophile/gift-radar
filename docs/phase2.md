# PHASE 2: запуск дополнительных collectors

PHASE 2 закрыта для проверенных scopes 2026-10-11. Последние simultaneous
collectors сохранили 40 Portals observations, 18 Tonnel и 80 Telegram quotes.
Проверены две Portals коллекции и Lucky Locket Tonnel по authenticated Telegram.
Сохранено 11 sanitized live captures. Tonnel использует curl-cffi==0.16.3 через
общий ReadOnlyHTTP guard; review — [phase2-research.md](phase2-research.md).
Portals read route публичен, валидность конкретного token не устанавливается.

[FINAL STATUS, ограничения и bounded команды](phase2-live-smoke.md).
При неисправном Docker используется отдельная native PostgreSQL база,
без volumes/reset.

## Конфигурация

По умолчанию `PORTALS_ENABLED=false`, `TONNEL_ENABLED=false`, scopes пусты.
Без scopes источник disabled. Portals дополнительно требует полный
`PORTALS_AUTH_TOKEN=tma <initData>`. Tonnel принимает необязательный
`TONNEL_AUTH_DATA`. Новый live probe подтвердил listings с сохранённым auth
и с пустым auth. Portals token остаётся требованием текущего client healthcheck,
хотя public provider route его не требует. Credentials вводятся только
в локальный `.env`/окружение, не в чат или Git.

`PORTALS_COLLECTIONS` и `TONNEL_COLLECTIONS` — JSON массивы mappings:

```json
[
  {
    "collection_id": "42",
    "source_collection_id": "00000000-0000-4000-8000-000000000001",
    "name": "Synthetic Gift",
    "mapping_evidence": "synthetic example; replace with verified evidence"
  }
]
```

Пример синтетический; его нельзя использовать как реальный mapping. `collection_id`
— настоящий base gift ID из официального Telegram, не serial/unique collectible ID.
В Portals `source_collection_id` — UUID коллекции из ответа площадки. В Tonnel
проверенный native collection ID неизвестен: задайте собственный постоянный route
key, например `telegram:<base_id>`. Его значение не отправляется Tonnel как filter;
для запроса используется точное `name`, но оно не становится primary key.

Для нового mapping сопоставьте конкретный collectible провайдера с официальным
Telegram gift, подтвердите base ID, slug, serial и attributes, сохраните evidence
в `mapping_evidence`. `uv run python -m app.adapters.mapping_smoke` повторяет
ограниченную authenticated проверку текущих scopes и сохраняет очищенные evidence;
она не меняет `.env`. Settings проверяет структуру/конфликты, но без доступа
не может доказать истинность произвольного введённого mapping.
Не выводите slug из display name/media URL, а base ID — из custom emoji ID.

После настройки включите только нужный источник и примените миграции:

```powershell
docker compose up -d --build
Invoke-RestMethod http://127.0.0.1:8000/health/collectors
```

Для уже собранного контейнера с изменённым только `.env`:
`docker compose up -d --force-recreate api`. Все коллекции выбираются из scopes;
автоматического обхода всех рынков/извлечения tokens из браузера нет.

## Контракт данных

Portals: allowlist только `GET https://portal-market.com/api/nfts/search`.
Tonnel: только `POST https://gifts2.tonnel.network/api/pageGifts`; это read query.
Никакие buy/offer/list/withdraw endpoints не разрешены. Redirects и env proxies
отключены; HTTP 401/403 не повторяются в текущем проходе; 429 Retry-After сохраняет
cooldown между проходами процесса. Перезапуск сбрасывает этот in-memory cooldown.
Таймаут охватывает чтение body; размер decoded response ограничен
`HTTP_MAX_RESPONSE_BYTES`. JSON числа читаются через Decimal, не float.

Tonnel transport использует Chrome TLS/HTTP profile curl-cffi с TLS verify,
discard_cookies и без внутренних retries; общий guard управляет cooldown.
Проверенный filter содержит только price/buyer/asset/gift_name, price_range=null.
Дополнительные server filters не используются; special rows исключает normalizer.

Собираются только самостоятельные обычные TON listings. Bundles, premarket,
неожиданная валюта, scope mismatch и malformed records отвергаются. Portals price
и Tonnel price — исходная quoted price. `fees=unknown` в provenance не означает
нулевую комиссию. USD/FX/net profit не вычисляются.

Portals public UI показывает GRAM. Exact API row price совпал с UI;
official native coin rename подтверждает тот же TON asset без FX. Canonical TON
сохраняет прежний ключ; provenance ссылается на
docs/evidence/phase2-portals-public-price-unit.json. Tonnel API явно содержит TON.

Для отсутствующих native attribute IDs используется `label:<sha256>` — fingerprint
source label, не Telegram document ID. Не объединяйте такие атрибуты между рынками
как подтверждённо одинаковые. Tonnel rarity извлекается из явного суффикса процента,
только если он точно представим целым permille; иначе численная rarity неизвестна.
Provider display names/raw User/Chat objects/owner personal profiles не используются
для cross-market identity и не собираются дополнительно.

Фактические Portals ответы содержат дробную `rarity_per_mille`. Она сохраняется
точной строкой в sanitized fixture; canonical integer rarity для неё unknown,
без округления. Валидная дробная rarity не отвергает весь listing.

## История и качество

`collection_aliases` хранит source route → canonical collection и evidence.
Повторная запись того же mapping idempotent; попытка переназначения на другую
коллекцию отклоняется. UPDATE/DELETE aliases запрещены DB trigger. У gifts появилось
`collection_verified`; только проверенные collection+serial могут объединяться
с официальным collectible, сохраняя отдельные native gift aliases. Partial unique
index защищает проверенную пару collection+number. Конфликт ID/slug не объединяется.

`listing_snapshots.provenance` содержит source endpoint, версию контракта, mapping
evidence и неизвестность fees. `collection_snapshots.quality` содержит число страниц,
отброшенных/дублированных записей и безопасный error_code. Всё append-oriented.

Полнота API не доказана: **все HTTP batches имеют complete=false**, даже после
короткой/пустой страницы. Run сообщает `partial`, обычно `coverage_unverified`.
Эти snapshots не закрывают исчезнувшие listings. Current active projection может
содержать устаревшие записи: будущая analytics обязана учитывать observed_at и
качество/coverage, а не считать active гарантией исполнимости.

Каждый источник имеет независимую asyncio task и transport lock/cooldown.
Ошибка одного источника не отменяет другие. SQL ingestion по-прежнему использует
transaction/advisory lock для согласования identities. В одной source run ошибка
завершает оставшиеся scopes этого прохода; ранее committed batches сохраняются.
Health сообщает последний сохранённый run для всех трёх источников, не только Telegram.

## Итог PHASE 2 и ограничения данных

Прямые listings обоих источников, verified mappings, bounded pagination,
sanitized fixtures, ingestion lag, SQL commits и изоляция ошибок подтверждены:
[live отчёт](phase2-live-smoke.md). PHASE 3 не начата.
Source timestamps Tonnel отсутствуют, feed latency неизвестна; provider numeric
rate window не установлен. Portals token validation невозможно доказать
public allowlisted route, принимающим absent/invalid auth.
Неподтверждённые sales/offers/fees остаются
явно обозначенным ограничением данных, без выдуманных записей и FX.
Пока `supports_sales_history=false`, `supports_offers=false`:
listings/исчезновения не порождают строки sales. Публичный стабильный контракт прочих
рынков пока не подтверждён. Это ограничение данных, а не доказанный trading edge.
