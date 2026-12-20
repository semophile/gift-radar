# PHASE 5.6 — Coverage, canonical evidence and transaction watcher V2

## Scope and runtime

Existing Telegram/Portals/Tonnel collectors remain in the same API/supervisor.
No marketplace write call, wallet, trading, transfer, new model or frontend was
added. Existing learning process, PostgreSQL process, .env, Startup shortcuts and
the 72-hour collection manifest were preserved. Additive migration
`e1122026a1001` creates watcher projection/history and canonical evidence tables;
history tables retain append-only triggers.

Initial controlled restart was performed at 2026-10-12 20:15 MSK.
Final correctness review found a time-decay bug in that deployed revision.
After the correction passed all tests, the user explicitly authorized one additional
controlled restart. It completed at **20:37:57 MSK**. Corrected event clocks and
decayed priorities are now observed in live queue history; no third restart occurred.

## DBAPIError root cause and regression

Perfume Bottle / TON reproduced SQLSTATE `57014` / QueryCanceledError at 15.3s.
Compact attribute loading materialized a quote-by-preceding-attribute history
join, then ranked the amplified intermediate result. The replacement uses
correlated LATERAL lookups per returned quote/kind, retaining both knowledge
clocks, carry-in and deterministic ordering. Same live scope completed in 3.36s.
Both subsequent complete diagnostics passes succeeded on **12/12 expected scopes**.
The dense attribute-history regression and ordinary compact/full as-of equivalence
tests pass on dedicated PostgreSQL.

## Coverage definitions

Historical known verified gifts and current active inventory are separate.
Active means the last known listed observation is within 900 seconds; it does not
mean a complete market or verified ability to buy. Currency rows never increase
distinct-gift totals. Provider fiat values remain separate from TON/XTR asks.
Once/twice counts use distinct value observation times. Checks after 1/6/24h
require elapsed time after the first observed baseline, not repeated fast polls.

Collection and source/currency counts have independent active denominators.
High-priority event coverage reports baseline coverage of recent stored strong
signals, repricing observations and strict complete-disappearance candidates;
it is not the same denominator as the current due high-priority queue. Strong
signals use the existing score criterion; no thresholds were reduced. Complete
disappearance uses exact scope/currency completion, with explicit partial veto
and the existing NONE empty-scan convention. It is only a candidate, never a sale.

Planning defaults: baseline10%, repeat5%, high-priority90%, active baseline10%.
Targets do not prove an edge. ETA uses newly obtained baselines over the preceding
six hours and the current fixed denominator; it does not predict catalog growth,
future throughput or identity eligibility. Only separately verified Telegram
identities can be polled by ValueInfo; HTTP-only gifts may not yet be eligible.

## Watcher policy and persistence

Configurable high/repeat/explore quotas default to 2/1/1. At20RPC/hour and normally
two identity/value calls per check, these reserve observation capacity without
raising the safe budget. Persisted target allocations advance the quota cycle
across one-item batches, retries and process restarts. Old discovery precedes new
high-priority arrivals in exploration. Per-gift cooldown, exponential failure
backoff, source flood-wait cooldown and all per-invocation reservations remain.

`value_watch_states` is a latest operational projection. Its separate
`value_watch_state_events` keeps append-only selection WHY, results and materially
changed queue state. Exact result retries are idempotent. Read APIs reconstruct
state from history with observation AND ingestion cutoffs.

The final correction adds separate `priority_event_key`/`priority_event_at`.
Unchanged price/status/currency refresh preserves this event clock even though the
projection knowledge timestamp advances. Old unbaselined listings can decay;
real repricing/owner/signal events renew urgency. Ordinary repricing is P1; sharp
repricing is P0 using the existing20% analytics criterion. Repricing comparisons
partition listing AND currency. Pending corroboration expires rather than being
renewed by identical refresh. Existing baseline/count/provider fields initialize
in bulk. These semantics have a PostgreSQL two-hour refresh regression.

Confirmed, fresh and aligned same-gift spreads can raise research observation
priority, never create arbitrage claims. Comparable B–E candidates require the
unchanged sample minimum and configurable evidence-quality minimum0.05. CPU work
is bounded and off the event loop. Listing activity is not transaction liquidity.

## Identity and comparables

`identity_evidence` stores canonical gift/source/native subject/listing/url,
origin snapshot, version, clocks and conflict reason. Status is one of
CANONICAL_CONFIRMED, CANONICAL_PROBABLE, CANONICAL_CONFLICT, UNRESOLVED.
Verified collection/number provenance or an exact authoritative Telegram URL is
required for confirmed decisions. Similar models or same numbers in different
collections do not establish identity. Conflicting attributes are retained;
prior conflicts do not silently become confirmed. URLs are strictly public and
sanitized; native marketplace IDs never masquerade as Telegram unique IDs.

Same-gift comparisons require confirmed evidence for the actual source snapshot,
same currency, both clocks known and source-time skew<=300s. Stale comparisons are
labelled STALE_CROSS_SOURCE_COMPARISON. Fresh cases are OBSERVED_SAME_GIFT_SPREAD;
potentially_executable/actionable remain false. Fees, settlement, transfer,
purchase/relist ability and execution are unknown. A new snapshot can temporarily
remain unresolved until the next300s reconciliation; a prior proof cannot silently
authorize changed metadata.

Comparables report A exact gift, B model/backdrop/symbol, C model/backdrop,
D model/symbol, E model, F collection separately. Median/MAD/IQR, retained outlier
annotations, independent gift counts, recency, stale fraction, partial penalty,
source-price agreement and skew feed a separate evidence-quality proxy score.
It is not a trading score or profit probability. No strong underpricing claim is
emitted by this read model. Canonical timelines include source appearances,
repricing, unconfirmed absence/reappearance, owner changes and separated sale
claims/transitions; partial scans never close lifecycle.

Fragment contributes source-native evidence only. Current public paths remain
unresolved/probable until authoritative mapping is available. Public historical
sale messages do not establish native execution receipts or training sale labels.

## Read APIs and observability

GET endpoints: `/coverage/status`, `/coverage/collections`,
`/coverage/watcher-queue`, `/coverage/errors`, `/sales/watcher-status`,
`/identity/status`, `/identity/conflicts`, `/identity/canonical/{id}`,
`/cross-market/same-gift`, `/cross-market/spreads`, `/comparables/{id}`.
List reads are paginated, bounded and DB-only; future cutoffs are rejected.
Safe error aggregation exposes code/source/scope/first/last/count/latest successful
source state. Unrecorded errors are unknown. Fragment/identity error-recording
storage failures cannot kill their independent retry loops. Monitor renders compact
coverage, queues/budget, identity, historical vs new sale counts and unknown execution.

## Live research at 2026-10-12 20:43:42 MSK

- Known verified gifts: **7,905**. The separately verified Telegram watcher-eligible
  subset has a smaller denominator; it is not the entire cross-market catalog.
- ValueInfo baseline: **45**. Checked twice: **21**; after1h:**18**;
  after6h:**11**; after24h:**0**.
- Fresh active gifts:**699**; active gifts with baseline:**11**.
- High-priority event baseline coverage:**0.688%**.
- Safe observed new-baseline throughput:**4.83/hour** over the previous6h.
  Fixed-denominator10% baseline planning ETA: read from current coverage response,
  not a guarantee and mostly
  based on the previous scheduler's throughput.
- Confirmed source-subject mappings:**8,066**; probable:**0**; conflicts:**0**.
  **158** canonical gifts have confirmed historical presence on2+ sources.
- Fresh multi-source active gifts:**0**; simultaneous fresh spreads:**0**.
- Fragment latest native subject decisions:**83**, confirmed canonical matches:**0**.
- Historical Telegram last-sale claims:**34**; new confirmed transitions:**0**;
  observed confirmed listing executions:**0**, wider execution coverage unavailable.
- Watcher succeeded after initial deployment; hourly budget:**20/20**.
  Bounded materialized queue:**2,074**, including74due high and1,996due rotation/low
  priority items. The queue is not the entire known market.

## Verification

Final corrected source: **1,099 pytest passed,1 Redis integration skipped**;
Ruff PASS; Mypy PASS83files. PostgreSQL tests include append-only/idempotency,
restart due state, semantic decay, currency partition, strict identity, partial
scan safety, source skew and GET source-history preservation. PowerShell5.1 parser,
ASCII UI, live GET/offline recovery/partial-source smoke PASS. Visible monitor:
one instance, title Gift Radar - Live Monitor.

13live read endpoints returned200; future cutoff422. Source snapshot prefix did
not change after GET reads. Snapshots grew **118,607 ->121,281**. Original seven
source-history prefixes also pass integrity; all12diagnostic scopes pass.
PostgreSQL/learning PID, .env modification timestamp, Startup shortcut hashes and
collection-window hash remain unchanged. No computer reboot or DB reset occurred.

Evidence files: `docs/evidence/phase5-6-validation.json`,
`phase5-6-live-smoke.json`, `phase5-6-runtime.json`, `phase5-6-live-prepare.json`,
`phase5-6-final-accumulation.json`, `phase5-6-db-regression-live.json`.

## Final runtime verification and limitations

The explicitly authorized second restart loaded the corrected policy. Live queue
records have separate persisted event clocks predating the latest refresh and
decayed low priorities; the PostgreSQL two-hour unchanged-refresh regression also
passes. Evidence: `docs/evidence/phase5-6-time-decay-live.json`.
Fresh same-gift overlap is still zero. Fragment canonical mapping/native execution
remains unverified. Coverage is low under the safe RPC limit, and no24h repeat
coverage is yet available. Queue and research capacities are bounded and explicitly
partial; baseline ETA uses past throughput, not a guarantee of future growth.
These limitations cannot be repaired by weakening thresholds or declaring a sale.
No new ML model or execution work should follow this phase.
