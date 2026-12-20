# Telegram provider value enrichment

The existing API process runs one bounded enrichment task using the same
`TelegramAdapter`, connection and serialized RPC lock as its listings collector.
No second Telegram session or listings collector is created. PostgreSQL advisory
lock `719304251` ensures that only one enrichment task operates on this database.

The first batch runs immediately when the configured Telegram collector starts.
Defaults are at most **20 actual watcher RPCs per rolling hour**, including
unique-gift identity/owner lookups and every retry. A normal fresh successful
gift costs two RPCs, so coverage is at most ten such gifts per hour. There is a
two-second gap between gifts in addition to the adapter's normal request interval. Targets
use priority and stratified bootstrap selection, with revisit slots reserved so
unknown gifts cannot consume all ongoing transition observations. New/repriced
listings, verified-complete disappearance and fresh stored strong signals receive
priority; a partial scan never generates disappearance urgency. Failed attempts
have durable clocks and bounded exponential backoff, so they do not starve others.
The persisted run interval survives process restart. Interrupted operational runs
are marked `interrupted`; successfully saved history is retained. An error for
one gift does not discard successful observations for other gifts or affect
Portals/Tonnel collectors. Telegram FloodWait cooldown is shared and durable.

## Configuration

Optional environment settings; no credentials are required beyond the existing
configured Telegram session:

```dotenv
TELEGRAM_VALUE_INFO_ENABLED=true
TELEGRAM_VALUE_INFO_INTERVAL_SECONDS=3600
TELEGRAM_VALUE_INFO_BATCH_SIZE=20
TELEGRAM_VALUE_INFO_REQUEST_GAP_SECONDS=2
TELEGRAM_VALUE_INFO_HOURLY_RPC_BUDGET=20
TELEGRAM_VALUE_INFO_WATCH_SECONDS=300
TELEGRAM_VALUE_INFO_BOOTSTRAP_CANDIDATES=2000
```

Enrichment only starts when collectors are enabled and Telegram is configured.
After deploying migration `c1122026a0801` (following `b1122026a0701`), restart the existing API through its
supervisor once to load the task. Do not launch a separate collector/client.

## Evidence and limits

The source contract is
[payments.getUniqueStarGiftValueInfo](https://core.telegram.org/method/payments.getUniqueStarGiftValueInfo)
and
[payments.uniqueStarGiftValueInfo](https://core.telegram.org/constructor/payments.uniqueStarGiftValueInfo).
The source returns localized fiat currency and integer amounts in its minor
units. Original numeric amounts/currency are preserved. No TON, USD or local FX
conversion is performed. Initial purchase information, current value, floor,
average and listed counts remain **provider estimates/metadata**, never listing
observations or independently verified execution prices.

`provider_value_snapshots` stores sanitized estimates and each poll's last-sale
fiat quotation. `provider_reported_last_sales` stores the provider's last resale
claim separately; the verified transaction `sales` table is untouched.

The logical latest-sale claim key is verified gift + provider event second +
Fragment flag. Repeated polls do not create another event. A changed fiat price
or currency is preserved in the next snapshot with
`reported_sale_quote_changed=true`; it does not create another sale or overwrite
the first claim. Multiple events in the same second cannot be disambiguated.
`fragment` means the provider set its Fragment flag; `not_fragment` does not
guess another venue. Owner evidence uses a stable session-keyed HMAC, not raw
wallet addresses, user IDs, names or returned users vectors. Only the optional
Fragment catalogue URL's known public `https://fragment.com/gifts[/...]`
host/path is retained; query, fragment and userinfo are stripped. It is never
automatically fetched.

`official_sale_evidence` only records a **new** official transition after a
previous known poll: its reported last-sale date must advance, and its event
time must be later than the baseline observation. Historical bootstrap is not
a live-confirmed transition. `event_at`, `observed_at` and `ingested_at` remain
separate. The non-Fragment venue is `unknown`. Native execution price/currency
stay null because offers/auction/receipt proof is unavailable.

`gift_owner_observations` stores verified unique gift identity, attributes,
discrete native asks and pseudonymous owner changes. Owner change is only
corroboration and cannot create sale evidence. Rotated HMAC key scopes are not
reported as owner changes. The response's unique ID, slug, base collection ID
and gift number must match the target exactly.

`value_info_attempts` reserves every actual watcher RPC before invocation,
with PostgreSQL reservation lock `719304252`. This also conservatively charges
legacy spike runs until one hour after their last heartbeat/end, so restart
cannot grant a second 20-call budget. These reservations and provider evidence
are append-only. The worker continues to share the existing Telegram cooldown.

This is a sparse **provider-reported latest-sale claim feed**, not complete sales
history, a transaction receipt or evidence of realized TON proceeds. Adapter
`supports_sales_history=false` and `supports_offers=false` remain unchanged.
Volume, liquidity, sales velocity and real profit are not inferred from this data.
Fields missing in the response remain null/unknown. A zero initial-sale date is
unknown; malformed, contradictory or future dates are rejected with safe error
codes. Historical estimates/claims have database append-only triggers.

Verified identity requires collection mapping, Telegram unique gift ID, matching
slug/number and the Telegram gift alias. As-of reads require both
`observed_at <= T` and `ingested_at <= T`; event time alone never backfills data.

## Read API and live evidence

- `GET /value-info/status`: last run, counters, freshness and provenance.
- `GET /value-info/gifts/{canonical-gift-uuid}?as_of=...&limit=100`: separate
  estimate snapshots and distinct latest-sale claims, including both clocks.
- POST/PUT/DELETE are unsupported. Reading does not call Telegram or write data.

A sanitized live fixture may contain this GET gift response (verified gift
identity, numeric values/currency, clocks and method provenance only). Never
capture the raw TL object, session, account, tokens or request metadata.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest tests\test_value_info.py tests\test_telegram.py -q
.venv\Scripts\python.exe -m pytest tests\test_value_info_repository.py -q
```

PostgreSQL tests require a migrated dedicated `*_test` database selected by
`TEST_DATABASE_URL`; they never substitute SQLite or clear the live database.

## Small-batch coverage correction

The original chooser restarted its bootstrap/revisit alternation at index zero
for each batch. A remaining hourly budget of two RPCs creates a one-gift batch;
that batch always selected a revisit and could starve unseen verified gifts.
Selection now continues a durable allocation stream derived from distinct
`(run_id, gift_id)` attempt reservations visible at the selection cutoff. Owner
and value RPCs, including retries, consume one allocation slot. Fresh processes
therefore retain alternating bootstrap/revisit slots without a new table or
changes to the 20-RPC/hour budget, failure backoff, or trading thresholds.
Bootstrap candidates of equal urgency prefer collections with fewer uniquely
observed gifts. Existing urgency and attempt-age ordering remain in force.
Partial disappearance still does not create urgency or sale evidence. The
coverage pool remains bounded and is not a complete marketplace sample.
Regression coverage uses fresh PostgreSQL sessions on repeated one-gift runs
and verifies both expansion and retained baseline revisits.
