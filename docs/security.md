# Безопасность и границы доступа

PHASE 0–2 — только наблюдение. Реальные покупки, отправка offers, размещение listings, transfer, withdraw и работа с wallet отсутствуют в разрешённом scope. `APP_MODE=paper` — обязательный режим, а не обещание будущего risk engine. Нельзя добавлять универсальный RPC/HTTP proxy через API приложения. HTTP read endpoints и правила mappings — [phase2.md](phase2.md).

## Telegram session

MTProto session даёт широкие права пользовательского аккаунта. Telegram не выдаёт отдельную read-only session для рынка: ограничение обеспечивается allowlist чтения в приложении. Разрешены только необходимые getStarGifts/getResaleStarGifts/getUniqueStarGift/getUniqueStarGiftValueInfo; library handshake/auth transport не является торговым execution. Не используйте wallet account или session третьей стороны. Автоматический интерактивный login при старте сервиса не нужен: без credentials collector disabled, при недействительной авторизации unavailable.

API_ID/API_HASH/session передаются оператором в локальное окружение. Не угадывать
credentials. Operator-run `scripts/connect-telegram.ps1` может авторизовать собственный
существующий аккаунт и записать выданную Telegram session прямо в `.env`, когда
пользователь явно разрешил настройку доступа. Телефон/код/2FA вводятся через getpass;
echo fallback запрещён. Helper отдельный от collectors, in-memory/no_updates,
не принимает signup terms и не выполняет market/wallet operations. Существующая
session не перезаписывается; логируются только fixed codes. `.env` должен быть
gitignored и untracked до login и до atomic save. Не читать чужие browser cookies
и не извлекать initData из записей пользовательского экрана. Полноценный live
smoke test требует авторизованной session; подготовленный helper без входа не PASS.

По явному разрешению оператора его marketplace auth можно перенести из вручную
выбранного запроса Mini App: `scripts/save-market-auth.ps1` →
`app/adapters/auth_import.py`. Clipboard читается один раз после подтверждённого
копирования; cURL разбирается как текст и никогда не выполняется. Для Portals
принимается GET только текущего origin `https://portal-market.com`, для Tonnel
POST только `https://gifts2.tonnel.network/api/pageGifts`. Сохраняется лишь
нужный auth в gitignored `.env`, остальные headers/body не сохраняются и не
передаются по сети. Импортер не включает collectors; конфликты/неверный формат
дают только фиксированный безопасный error code. История clipboard ОС не
используется; текущий clipboard после успешного импорта очищается.

## Хранение и журналирование

`.env`, session файлы, authData/initData, cookies, API keys, seed phrases, private keys и database dumps с персональными данными не входят в Git, Docker build context или fixtures. `.env.example` содержит только пустые секреты/локальные примеры. SecretStr маскирует представление объекта, но **не шифрует** секрет в памяти. Ограничить права на локальный env и session; в deployment использовать secret mount/secret manager. Не помещать секреты в командную строку.

Логи должны содержать тип ошибки и безопасный код, а не repr(exception), request headers, connection URL с паролем, session или полный provider response. Raw payload хранить только после явной whitelist/sanitization; owner IDs являются персональными данными, собирать минимум. Полные User/Chat объекты из MTProto не сохранять без необходимости. Синтетические fixtures нельзя выдавать за реальный рынок.

## Third-party review

Для Tonnel добавлен HTTP transport curl-cffi==0.16.3 (MIT), не marketplace SDK.
До установки прочитаны upstream docs/source и PyPI wheel/dependencies:
[review](phase2-research.md). Auth передаётся только exact Tonnel read endpoint.
Transport не принимает Cookie headers, не сохраняет Set-Cookie, не следует
redirects и не использует env proxies. TLS verify включён; decoded body/timeout/
retry/cooldown ограничивает общий guard. Это review необходимых client options,
не полный native dependency security/CVE audit.

Подробные версии и источники — [research.md](research.md). Kurigram имеет доступ к session; pin dependency и проверять updates до deployment. Marketplace wrappers не установлены как обязательная часть проекта: portalsmp смешивает credentials через mutable headers, tonnelmp содержит write endpoints и несогласованные зависимости, TelegramGifts делает git cache внешних assets. GiftAsset MCP намеренно обрезает результаты, использует configurable API host и требует отдельного license/token review. Это конкретные наблюдения статического чтения, не доказательство malicious поведения или полного отсутствия уязвимостей.

Для будущих HTTP adapters: HTTPS и allowlist hostnames, не следовать redirects с Authorization на чужой origin; bounded timeout, response size, pagination и concurrency; 429/Retry-After и Telegram FLOOD_WAIT соблюдать, а не обходить. Любой malformed/schema-changed ответ завершает run как incomplete/error и не становится пустым успешным snapshot. Не логировать server body при auth failure. Запретить произвольные URL из metadata во внутренних fetchers, чтобы не создать SSRF.

## Целостность истории

Пара source/source identifier и подтверждённый Telegram slug/ID разделены; display name не ключ. Сохранять source event time и observed_at, точную исходную валюту и Decimal amounts; не подменять неизвестный FX нулём. Duplicate events не увеличивают продажи. Listing disappearance не подтверждает sale. История append-oriented, out-of-order observations не откатывают latest state. Будущие backtests используют только информацию, уже доступную на момент signal; поздно полученное старое событие не разрешает future leakage.

## Развёртывание

Локальные Postgres/Redis/FastAPI порты ограничить loopback; не публиковать health/debug API в Internet без auth/reverse proxy. Development passwords из Compose не являются production credentials. Migration role и runtime role в production разделить. Redis не заменяет durable PostgreSQL history. Backup/restore, TLS, dependency CVE scan, lockfile review и retention policy — отдельные deployment обязанности; наличие документа не означает, что эти процедуры уже проведены.

При утечке session/token: отключить collector, отозвать credential у Telegram/provider, удалить из logs/artifacts/history по процедуре, выдать новый и проверить access logs. Простое удаление файла из последнего commit недостаточно.

Live execution допускается только отдельным будущим заданием и отдельным module/risk boundary с multi-gate enablement, explicit limits и kill switch. PHASE 1 не должен содержать dormant purchase implementation.

PHASE 4 simulation не импортирует adapters/market SDKs и не получает wallet keys.
POST для signals/paper/backtest API нет. Явный runner пишет только simulation
records; GET читает public immutable artifacts и не заполняет orders. Source
history/seller/auth payloads не копируются в artifacts. Real fills не подтверждены;
режим optimistic/conservative тоже не даёт права выполнять операции на рынке.

PHASE 5 сохраняет эти границы: discovery использует только прежние allowlisted
read endpoints, research работает по snapshots и не вызывает adapters. Tokens
остаются в ignored `.env`; supervisor/startup shortcut не содержат credentials.
Runtime metadata/logs находятся в ignored `.local-runtime`. Public evidence
содержит только collection/gift identity, атрибуты, quality и aggregate counts.
Source health публикует safe codes. Никакие threshold variants автоматически
не применяются; wallet/market write capabilities остаются выключенными.
