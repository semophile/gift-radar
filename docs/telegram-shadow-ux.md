# Telegram UX simplification and exact marketplace links

## Result

Normal messages use concise Russian. The first level shows the gift, native ask,
marketplace, up to three recorded/fact-supported reasons, a data-quality category and
one observation disclaimer. No raw reason/risk codes, tier letters, unknown walls,
numerical confidence/profit probabilities or repeated PAPER ONLY banners.

Canonical cached images are used as photos when already safely available; otherwise
delivery is text. Image enrichment never blocks the alert. Buttons expose Why, Similar,
Visual, Outcome and Status. The outcome button reads existing tracking; it does not
create a second watcher, increase a budget or subscribe to new source requests.

`/start` and `/help` return onboarding only. They do not create a test alert or show a
SKIP decision. The legacy automatic smoke flag is disabled locally and is no longer
called by the worker. Only an explicit allowlisted admin `/testalert` creates a message
marked `🧪 TEST — НЕ СИГНАЛ`, without a market price/recommendation. Tests remain excluded
from performance. Existing historical messages/decisions/delivery records were not edited.

`/debug` and `/debugdecision <id>` retain bounded technical diagnostics for the private
administrator. Source codes, clocks, versions and evidence remain in immutable data.
Normal callbacks translate known codes; unrecognised codes become a general limitation,
never an invented positive reason. Replayed updates are idempotent; a three-second
per-button debounce handles rapid double-clicks. Intentional commands are not debounced.

## Status integration defect

The bot's DEGRADED/unavailable fields were caused by its new **SQL status query**, not
wrong ports, credentials or collector failure. Repeating a JSON expression in SELECT and
GROUP BY produced independent asyncpg bind parameters. PostgreSQL could not prove they
were identical and raised GroupingError. The presentation read model now groups by its
fixed first projection (`GROUP BY 1`). A real PostgreSQL regression test exercises the
complete status refresh, including counts and last-completed learning metrics.

Live collector/API, learning health and private bot status all returned 200 after the fix.
The bot reads only four bounded local endpoints for status, once/minute; `/status` reads
the precomputed checkpoint. If core health cannot be confirmed, the consumer sees one
short unavailability explanation and a timestamp, rather than a field-by-field unknown wall.
Optional expensive core monitor endpoints can still time out under load; none was altered
to make the Telegram status green. Full monitor smoke results are retained in evidence.

## Direct links: verified resolution, not guessed IDs

`app/alerts/links.py` reads the requested canonical gift's listings only: maximum 50
listings, 200 aliases, indexed latest snapshots and latest identity proofs. Both knowledge
clocks are respected. It does not match by display name, select another gift's URL or
filter away a later contradictory identity proof. Current identity conflicts suppress
unsafe cross-market links. Labels come from the catalogue only after canonical resolution.

The exact persisted listing URL is preferred; a verified identity URL can be used when
it references that immutable source snapshot. URL origin and gift-native path are checked.
Homepages, guessed URLs, request credentials, API endpoints and buy/modal query strings
are excluded. Marketplace buttons contain only `text` and `url`: open-only.

Live audited Getgems/Portals/Tonnel snapshots had null `listing_url`. Telegram persists
exact `https://t.me/nft/<slug>` links. A bounded official-site audit verified Getgems item
routes against **two already collected, canonically confirmed gifts**:

- Fresh Socks #17201: matching collection/NFT address and official Telegram link.
- Snoop Dogg #269296: matching collection/NFT address and official Telegram link.

Direct HTTP reads returned 403; normal read-only IAB pages resolved both exact items.
No wallet connection, buy, offer or other state-changing action was clicked. The resulting
contract is `getgems-collection-item-browser-verified-20261015-v1`:

`https://getgems.io/collection/{verified_collection_address}/{verified_nft_address}`

Derivation requires an existing confirmed canonical proof and an existing source collection
mapping matching the current snapshot's provenance. Friendly source-native NFT addresses
are required; unverified IDs, numbers and display names never authorise derivation.
Proof: `docs/evidence/telegram-alerts-url-contract-20261015.json`.

Portals and Tonnel have no independently verified derived-link contract in this pass.
They get a button when an exact safe URL is persisted; otherwise it is omitted. No claims
of universal direct-link coverage are made. A verified historical Telegram gift page can
be offered separately as `Карточка подарка в Telegram`, without representing it as a
fresh native listing or attaching an old price.

Only fresh listed snapshots provide marketplace prices, using the existing upstream
freshness duration. Latest missing/stale/future-ingested observations do not fall back to
older active asks. One cheapest observed ask is shown per source/currency; TON and XTR are
never converted or compared with each other. `Где ещё есть` appears only for multiple
sources with reliable current links/asks, with the observation timestamp. This current
link context is stored separately from the original decision cutoff/reasons/score; it is
not fed into ML or retrospectively used to explain the decision. Optional link lookup is
read-only and bounded to 1.5 seconds/750 ms per SQL statement; failure omits links rather
than delaying source enrichment or inventing them. A link cannot be promised for a source
that supplies neither a persisted URL nor a verified route contract.

## Consumer examples

The following WATCH examples are **synthetic documentation only**, never production
decisions or messages. Existing live decisions remain SKIP unless the core itself changes
its verdict; notification thresholds and decision gates were not weakened.

### /start

> Gift Radar 🔭
>
> Я слежу за рынком Telegram Gifts и сам пришлю подарок, если Radar посчитает его интересным.
>
> Пока система работает в тестовом режиме — покупки она не совершает.
>
> /status — состояние радара
> /performance — результаты прошлых сигналов

### WATCH (synthetic)

> 🔥 Radar нашёл интересный подарок
>
> Plush Pepe #777
> Portals · 22.4 TON
>
> Почему заметил:
> • Цена ниже похожих предложений.
> • У подарка необычный номер.
> • Мало более дешёвых похожих предложений.
>
> Данных: средне
> Ликвидность: пока изучается
>
> Где ещё есть:
> Getgems — 21.8 TON
> Portals — 22.4 TON
>
> ⚪ Тестовое наблюдение, не рекомендация покупать.

Buttons open the exact verified item pages, not collection/home pages. A source without
a reliable link is not invented to complete the example.

### STRONG WATCH (synthetic)

> 🚨 STRONG WATCH
>
> Fresh Socks #777
> Getgems · 10 TON
>
> Почему заметил:
> • Цена ниже похожих предложений.
>
> Данных: средне
> Ликвидность: пока изучается
>
> ⚪ Тестовое наблюдение, не рекомендация покупать.

### Later outcome (synthetic)

> 🟡 Обновление по сигналу
>
> Продавец изменил цену.
> Было: 21.8 TON
> Наблюдали: 20.9 TON
> Продажа пока не подтверждена.

Transfers, owner changes, provider SOLD and verified execution remain separate facts.
Unknowns are not negatives; a disappearance does not become a sale. Real verified price
is displayed only when the existing verifier actually provides it.

## Presentation policy and checks

The evidence confidence category uses the existing `data_quality_proxy` score only:
below 0.4/absent → мало данных; 0.4–<0.7 → средне; >=0.7 → много данных. These are explicit
UX-v2 display bands, not profit probabilities, learning thresholds or trading gates.
Comparables show at most five useful non-E records, relative time anchored to the saved
decision cutoff, and plain descriptions. Technical tiers/descriptor details remain debug-only.

Focused UX/bot/PostgreSQL tests: **88 PASS**. They cover onboarding-only Start, explicit
test exclusion, humanised codes/times, compact degraded status, debug availability,
photo/text fallbacks, double-click debounce, unchanged immutable decisions, session-lease
reconnection, exact URLs, wrong canonical gift/reassigned identity, conflicts, stale/missing
and future-ingested listings, missing URLs, no guesses and open-only buttons. Full-suite,
Ruff, Mypy and live receipts are recorded after the final run in sanitized evidence.

Core collectors, Flip logic, ML/validation/freshness thresholds, 400 RPC/hour watcher,
TONAPI execution policy, append-only market history and real-trading-disabled state are
unchanged. No new dependency, collector, wallet or marketplace mutation was introduced.


## Final verification receipt (2026-10-15)

Final verdict: **TELEGRAM_SHADOW_UX_READY**. User confirmed the simplified interface is understandable.

- Full pytest: **1459 passed, 1 skipped**, 1 upstream Pyrogram deprecation warning; 675.08 seconds.
- Focused alert / UX / PostgreSQL suite: **88 passed**.
- Ruff: **PASS**. Mypy: **PASS**, 119 source files.
- PowerShell 5.1 mock parsing/rendering/recovery regression: **PASS**.
- Full live monitor completeness: **PARTIAL**. Optional existing core read endpoints still exceed the bounded monitor read window. This was not hidden or repaired by changing collector/query/timeout policies.
- Private bot live status: **ONLINE** after bot-only restart; collector API and learning health HTTP 200. Core collector, learning and PostgreSQL PIDs unchanged.
- One earlier explicitly authorized TEST remains acknowledged once after restart. No automatic TEST; no real WATCH alerts existed at this audit cutoff, so real WATCH delivery is not claimed.
- Exact Getgems item route verified on two public collected items; current canonical Snoop Dogg link resolved from live PostgreSQL. One optional Fresh Socks read exceeded its bound. Portals/Tonnel links without persisted verified URLs remain omitted.

Sanitized final receipt: [telegram-shadow-ux-final.json](evidence/telegram-shadow-ux-final.json).
The known optional monitor read-timeout limitation is separate from the healthy bot precomputed status backend.
