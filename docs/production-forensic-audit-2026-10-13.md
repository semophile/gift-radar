# Gift Radar — production forensic audit, 13 October 2026

## 1. Executive conclusion

The remaining bottleneck combines watcher throughput, partial coverage, identity/
execution evidence quality and insufficient chronological history. The audit did
not find evidence that zero spreads or zero validated models should be forced
upward. A reproducible unknown-attribute acceptance defect was fixed. New parser
diagnostics and causal late-identity events are deployed. All four collectors
remain alive, PostgreSQL and learning stayed running, and raw evidence remained
unchanged in the 200-row production control sample. Two API-only replacements
used the existing supervisor; no parallel collector or migration was introduced.

Measurements have their own UTC cutoffs in JSON. Moscow is UTC+03:00. The main
funnel/learning snapshot below is 04:30 Moscow; final API smoke is approximately
04:39 Moscow. Counts from different cutoffs must not be treated as simultaneous.

## 2. Confirmed defects and missing observability

### Unknown owner attribute silently accepted

Observed: `_owner_observation(raw_unique(attributes=[object()]), target())`
returned a successful owner observation with zero attributes. Expected: unknown
payload classes must remain visible and rejected. The smallest fix replaces the
catch-all attribute skip with `unsupported_shape` at `attributes`. The known
`StarGiftAttributeOriginalDetails` constructor is explicitly ignored because it
contains private provenance. Known model/backdrop/symbol payloads still parse.
Regression: `tests/test_watcher_diagnostics.py`, including unknown shape, valid
private original details, identity mismatch and negative native ask cases.

This reproduces a defensive parsing defect. It does **not** prove the cause of
the 92 historical production failures; those failures lacked stage evidence.
Contract checked against [Telegram StarGiftAttribute](https://core.telegram.org/type/StarGiftAttribute).

### Parser failure metadata was incomplete

Old evidence stored a coarse error and sometimes a stage, but not owner/value
success, safe category, collection, prior failure or allocation lane. These are
now appended to existing SystemEvent rows. Stages remain identity, owner,
attributes, native_asks, canonical; `pre_parser` marks failures where none applies.
The value response component is recorded separately. Error categories are finite;
exception bodies, private owner vectors and raw Telegram responses are excluded.
Native PostgreSQL regression proves owner-success/value-failure is recorded
without exporting provider error text. Historical missing fields remain unknown.

### Late identity had no causal read model

Previously the audit could list late inventory candidates without retaining a
resolution timeline. `getgems_late_identity_resolution` now reuses immutable
SystemEvent rows. Stable IDs deduplicate event/gift/status across restarts;
candidate and verified are separate events. Verification requires a known
confirmed Getgems native-asset identity, consistent collection and gift number.
The latest identity decision is used; an older confirmation cannot override a
later conflict. Existing verified collection scopes are required; no mappings
are invented. Unverified collections stay unresolved.

The source row's gift_id/payload/clocks remain unchanged. GET
`/getgems/evidence?source_event_id=<UUID>&as_of=<aware timestamp>` exposes an old
event without depending on it remaining among the newest 200 rows. GET remains
read-only. Batch resolution readers use one temporal event query, not one query
per response item. Capacity guards remain 200 source rows and 4,000 resolution
rows; reconciliation uses at most 200 candidates per cycle in the existing worker.

### New query prevented from reaching production in its slow form

The first candidate join exceeded the five-second read-only EXPLAIN timeout
(SQLSTATE 57014). An exact collection/number join, scoped materialized ID CTE and
boolean predicate matching the existing partial index removed the broad gift
lookup. Final representative EXPLAIN ANALYZE: approximately 263 ms. No index or
schema migration was needed. Local reconciliation is separately time-bounded;
failure records a safe reason and does not terminate marketplace collection.

Regression: PostgreSQL late-resolution tests cover both clocks, replay, original
row immutability, historical analytics extraction, verification basis, read API
and the invariant that identity never confirms execution.

## 3. Investigated but not demonstrated bugs

- Historical parser failures: 92 failures on 52 gifts; 40 repeat failures on ten
  gifts. Ten of 52 failed gifts later had successful value observations (19.23%
  gift-level recovery, **not** a per-attempt retry success rate). Exact historical
  stages/response classes cannot be reconstructed. Six collections are involved;
  the largest has 28 failures on 16 gifts. No stage-bearing new live failure was
  observed during this audit. Synthetic safety fixes do not retrospectively
  classify these incidents.
- At 04:30, retained operational runs totalled 296 attempted gift polls: 204 saved
  value polls and 92 failed. Of the 204, 184 match a preceding owner observation
  within two minutes; 20 legacy value-only polls predate owner instrumentation.
  Owner-only observations without a following
  value observation in a two-minute window: zero in the retained sample. This
  matching heuristic is labelled a diagnostic proxy. Old pre-owner-instrumentation
  polls are not converted into failed-owner counts. Value-success/owner-failure is
  not a regular watcher path because the owner read comes first.
- Tonnel: latest nine scopes received 180 records and rejected seven (3.89%).
  Premarket and Dutch auction remain excluded, collection mismatch remains
  malformed. All reasons are retained; rejection fractions and flat-contract JSON
  are checked by tests. No new valid-payload Tonnel parser defect was demonstrated.
- Source health/freshness is not gift-level freshness. Partial scans retain old
  last-known listed states; they do not establish that those asks are executable.
- Validated=0 is consistent with the policy and available chronology, not a reason
  to reduce thresholds.

## 4. Causal / temporal integrity

Production late-resolution evidence at 04:31: 29 SOLD source-event candidates,
21 subsequently verified identities. These are overlapping stages, not 50 sales.
Verified identity does not mean verified execution. Original-observation SOLD
identity counts at 04:30 remain 207 known and 1,314 unresolved (1,521 provider
events, grouped by native event key within the original classification).

The production control sample of 200 raw Getgems rows has identical before/after
hashes. For the selected actual event, source gift_id remains null. Its old-cutoff
GET returns unresolved; current GET returns verified. Both requests return HTTP
200 and one source event. Resolution execution_confirmed and
learning_sale_label_eligible remain false.

Both observed_at and ingested_at gate resolution visibility. Raw history is not
rewritten; later resolution cannot enter the tested earlier cutoff. Learning
uses frozen forecasts and causally recorded ask-proxy outcomes, not these history
events. Provider SOLD, disappearance, owner change and execution stay distinct.
Unavailable future cohorts remain unavailable, never negative sale labels.

## 5. Watcher capacity and allocation

The hard rolling budget remains 20 RPC/hour. Measured maximum retained ledger
usage is 20. Failed/disconnected requests remain conservatively charged. A durable
pre-invocation reservation is not released after failure; whether an old process
crashed between reservation and invocation is unavailable from historical data.

Two latest complete runs (five targets each) used 20 RPC for ten complete checks.
Reconstructed requested lanes: high 5, repeat 2, explore 3, consistent with the
2:1:1 cyclic policy and this slice's starting position. All three explore targets
had zero prior gift RPC. Priority classes overlap lane eligibility: a high-priority
revisit can occupy a repeat slot. The reconstruction deliberately excludes
incomplete runs; future events now record lane/index directly.

At 04:30: 2,869 tracked targets, 2,860 due, 2,790 never attempted (97.25%). These
are the bounded scheduler projection, not all marketplace gifts. Queue age
p50/p90/p95/p99 is approximately 8.27 hours; oldest due is 12 October 20:14 Moscow.
Recent complete batches produced two and three new baselines respectively.
The theoretical maximum is ten checks/hour or 240/day, giving a lower bound of
11.63 days for one pass over the 2,790 never-attempted tracked targets, with zero
growth, zero failures and no revisits. At 2.5 new baselines/hour, that same static
pool would require about 46.5 days; this is a conditional projection, not a promise.

Budget boundaries, separate connections/restart and concurrent last-slot claims
are tested on native PostgreSQL. Exactly one contender gets the last slot.
Failure fairness, never-attempted ordering, successful old gifts and restart-
persistent allocation remain covered. No new scheduling defect was demonstrated.

## 6. Multi-source funnel

04:30 snapshot; gift counts, exclusive first-drop accounting:

| Stage | Count |
|---|---:|
| Historically confirmed across sources | 234 |
| Last observed listed ask state across two sources | 234 |
| Simultaneously fresh across two sources | 0 |
| Currency compatible after freshness | 0 |
| Market compatible after currency | 0 |
| Comparable authorized quotes | 0 |
| Observed spread candidates | 0 |
| Fresh executable spreads independently established | 0 |

All 234 candidates first drop at stale_source. Later stages were not reached;
their zeros do not identify separate currency/attribute defects. Freshness is
900 seconds from observed_at; maximum pair skew is 300 seconds. Both knowledge
clocks must be <= cutoff; recent ingestion cannot freshen an old observation.
Future timestamps fail the as-of guard. The monitor's active metric is a fresh
authorized comparison metric, whereas the second row above is retained last-
known state. Execution still additionally lacks verified settlement/fees/transfer
assumptions, even if an observed spread eventually becomes available.

## 7. Learning readiness

v2 at 04:30: 14,288 forecasts; 3,043 past target time; 2,387 available evaluations;
656 unavailable future cohorts. These evaluations are correlated cohorts, not
independent hours or sales. Largest reported independent tick count: 28.
Across reported folds, maximum training ticks is 20/100 and maximum validation
ticks is 7/24; these maxima need not belong to the same model. Ready quality folds:
zero, while each model requires two. Training span must be at least seven days;
validation span at least two days. Existing row, purging, baseline and interval
coverage gates are unchanged.

`learning-readiness-dimensions.json` reports 120 collection/currency/horizon/version
states (60 v2), their fold counts, ticks and blockers. Training/validation durations
not present in old reports are explicitly unavailable rather than inferred.
The existing `/learning/models` read API exposes report folds/reasons and policy.

Frozen features honor knowledge cutoffs; mature target time is enforced;
recorded outcomes are gated by recording/as-of clocks. Baseline and experimental
errors use the same eligible labels. Chronological training requires label
availability before validation start, and purging is covered by tests. Current
errors remain mixed and independent evidence is short. **No evidence yet of
consistent outperformance.** Evidence supports changing validation thresholds: No.

## 8. Verification

- Full pytest: 1,294 passed, zero failed, one skipped; native PostgreSQL enabled on
  isolated gift_radar_test, never production reset.
- Focused: 419 passed, zero failed/skipped, including identity, owner/value,
  allocation/budget, Getgems resolution, learning and Tonnel safety.
- Ruff: PASS. Mypy: PASS, 89 source files.
- PowerShell 5.1: PASS for parsing/ASCII, real GET endpoints, offline recovery,
  freshness/error/missing-source colors, dataset growth and partial scans.
- Skipped: tests/test_repository.py::test_fastapi_lifespan_health_and_redis,
  unavailable local Redis. PostgreSQL-only lifecycle has a separate passing test;
  this limits confidence in optional Redis health, not the tested native pipeline.
- Known dependency warning: Pyrogram event-loop DeprecationWarning.
- Final identity HTTP 200 in 1.509 s: 13,859 confirmed mappings, zero conflicts,
  234 cross-source gifts. All four source workers alive with fresh source data.
- API 8000 has one listener; learning 8001 PID 3828 and native PostgreSQL PID 15524
  unchanged. Supervisors 3520/22588 and monitor 19384 remain alive. Autostart,
  credentials, RPC limit, trading mode and thresholds were not changed.

## 9. Evidence files

All paths below are relative to C:/Users/nozi/Documents/giftproject/docs/evidence/.

- next-audit-before.json; next-runtime-before.json
- owner-parser-stage-audit-20261013T013011.json
- owner-poll-completeness.json
- watcher-allocation-audit-20261013T013011.json; watcher-allocation-proof.json
- multisource-funnel-audit-20261013T013013.json
- getgems-late-resolution-audit-20261013T013017.json
- learning-readiness-audit-20261013T013017.json; learning-readiness-dimensions.json
- next-query-plans.json; next-baseline-errors.json
- next-raw-before.json; next-live-proof.json; next-live-proof-final.json
- next-audit-after.json; next-audit-final-after.json; next-runtime-after.json
- next-watcher-runtime.json; next-focused-validation.json; next-full-validation.json
- next-bottlenecks-summary.json

Older phase evidence remains separate. New source observations contain no token,
cookie, initData or private Telegram response. The audit creates no execution
labels and changes no raw source history.

## 10. Single best next engineering action

Run a small read-only independent execution-receipt verification spike for Getgems
SOLD events whose canonical identity is now verified. Keep off-chain or unprovable
events unavailable. This is a future engineering task, not enabled in this audit;
its purpose is to establish transaction truth, not generate trades or better PnL.
