# Learning integrity and TONAPI shadow verification — 2026-10-15

## Executive verdict

The ask research engine can benefit from continued chronological collection.
Frozen predictions, actual label knowledge clocks, two purged folds and baseline
gates remain mandatory. Model superiority and economic edge have not been proved.
The new numeric challenger and ablations are research diagnostics, not a new live
selection strategy. Execution probability remains unavailable. TONAPI code is
prepared in shadow mode; its production key is absent. Live on-chain verification
is therefore not claimed. Coverage and strong execution evidence remain separate
limitations alongside calendar history and model quality.

## Confirmed defects fixed

### Historical attribute compaction could erase past information

The historical compact query chose the latest attribute at the request's final
knowledge cutoff for each quote. A newer attribute observed before the quote but
ingested later could replace an older, actually known attribute. Replaying an
earlier frame then rejected the newer attribute on its ingestion clock, but the
older attribute had already been omitted. This changed past features by erasure.

Historical windows now retain bounded immutable attribute transitions. Point-in-time
reads retain indexed compaction. Capacity overflow remains an explicit refusal;
no timeout/cap has been increased. The PostgreSQL regression
`test_late_attribute_cannot_erase_an_earlier_vector_in_historical_window` verifies
that the earlier attributes and complete feature frames survive late ingestion.
The model code digest now includes repository and analytics extraction code, so
an extraction change cannot silently reuse the prior model implementation ID.
Raw observations, attributes and existing forecasts are preserved.

### Coverage monitor rejected a growing dataset at 50,000 listing rows

Live `/coverage/status` returned `coverage_capacity_exceeded_no_silent_sampling`.
The counter was loading listing/currency states into Python, although the monitor
needed coverage summaries. At verification there were 53,597 eligible latest states.
An exact SQL aggregation now returns 99 scope/collection/global summary rows,
preserving gift deduplication, currencies, both knowledge clocks, strict complete
disappearance and source partial-scan precedence. The existing configuration cap
now bounds summary output (the three grouping levels), rather than rejecting a
valid market because its underlying listing rows exceed that cap. No rows are
sampled, and no configured cap or timeout was increased.

Native PostgreSQL tests compare all returned metrics against the previous
bounded reference at multiple cutoffs and test two currencies of the same gift.
Focused coverage/watcher checks: **19 PASS**. A read-only live EXPLAIN/ANALYZE
measured **3.234 s**, using the unchanged 12-second SQL guard. The first cold/load
run took 7.978 s; resource contention can still affect latency.

## Architecture improvements

- Explicit feature set, label policy, execution policy, code/data digests,
  training cutoff, fixed hyperparameters and deterministic family IDs.
- Bounded `/learning/readiness` reports independent ticks, required ticks,
  per-fold rows/calendar spans, blockers, baseline metrics and uncertainty state.
  Ranking is an explicitly bounded recent sample, not a census of every model.
- Persistence and CatBoost keep their existing forecast behavior. A fixed L2
  numeric linear challenger and four numeric feature-family ablations compare
  the same eligible held-out rows. They run only after existing fold quality
  gates, with an explicit 5,000-training-row research resource limit. They never
  change the production model selector or thresholds.
- Registry transition validation supports candidate, experimental, validated,
  champion, degraded and retired. The worker does not automatically invoke
  champion promotion. Replacement requires a comparable dataset and practical
  improvement in both quality folds. No ensemble was enabled.
- Read APIs project away `model_json` in PostgreSQL before transport. Model SHA,
  versions, fold reports and provenance remain available.
- `/learning/drift` exposes bounded paired mature-error diagnostics. Other drift
  dimensions explicitly remain unavailable without supported comparable windows.
  Feature-time IQR/cohort-size regimes are labelled as observed quality regimes,
  not transaction activity or future-return regimes.

## TONAPI integration

Direct typed REST reuses existing **httpx 0.28.1** (`>=0.28,<1` dependency policy).
No SDK or new dependency was installed. Contract: `tonapi-rest-v2-2026-10-15`.
Mode: shadow. Configuration: key required; disabled until explicitly configured.

Only GET `/v2/nfts/{address}`, `/v2/traces/{hash}` and optional
`/v2/events/{hash}` are allowed. Network origin is fixed and redirects are denied.
The API key is a repr-hidden SecretStr and is never included in evidence, logs,
error messages, monitor output or query parameters.

The verifier uses existing append-only `marketplace_evidence` with source
`tonapi`, plus existing restart-safe `marketplace_checkpoints`. Its task runs
independently inside the current learning service. It never starts a marketplace
collector. PostgreSQL schema changes were unnecessary.

Defaults: 0.2 RPS, 30 actual HTTP attempts per rolling hour, one concurrent request,
five candidates per cycle, two-day candidate window, 128 trace transactions and
2 MB response limit. Pre-invocation reservations include failures/retries and
survive restart. Retry-After cooldown is persisted. Ordinary transient failures
have finite retries; budget/cooldown do not become negative labels. Confirmed
identity candidates have priority; due checkpoints allow late identity resolution
to be reconsidered. Offchain/custodial events remain explicitly unavailable.

Proof policy requires a provider SOLD candidate, confirmed canonical NFT,
matching provider transaction, successful TEP-62 transfer/state change, prior
sale-contract binding and compatible linked buyer payment/successful seller
receipt for `EXECUTION_VERIFIED`. Optional actions only help identify counterparties;
the low-level transaction facts must converge. Current owner state is not proof
of historical ownership. A transfer alone has the weaker
`NFT_TRANSFER_VERIFIED` status. This is independent indexer evidence, not a full
cryptographic liteserver/block-proof implementation.

Attached TON includes gas/excesses and is not automatically an effective sale
price. `execution_amount=None`, `execution_price_verified=false` remain correct
until a separate settlement policy/decoder can establish the exact amount.
Every receipt remains ineligible for production learning labels, including
research executions. No existing provider evidence or official sale policy was
rewritten. Network/NFT/transaction logical IDs and content uniqueness prevent
repeat traces from becoming new learning labels. Changed evidence can remain
separate append-only observations of the same logical event.

### Verification examples

Synthetic contract fixture: matching provider candidate + canonical NFT + raw
trace transfer + linked buyer payment + successful seller receipt yields
`EXECUTION_VERIFIED`, **price unverified**, **learning label ineligible**.
Removing the prior contract binding yields only `NFT_TRANSFER_VERIFIED`.
An action alone, an emulated trace, conflicting identity, ambiguous transfers or
an HTTP outage cannot produce an execution label. This is a tested synthetic
example, not a claimed live execution.

The real ten-row recent provider sample had no canonical identity stored at its
original observation; several were explicitly offchain. This sample is not a
population estimate. A key alone does not fix canonical coverage or create a
blockchain transaction for an internal marketplace sale.

### Local configuration

1. Open [TonConsole](https://tonconsole.com/), sign in and obtain a TONAPI token
   for the intended project/plan. The official [authorization guide](https://docs.tonapi.io/tonapi)
   identifies TonConsole as the token provider and uses Bearer authorization.
2. Open `C:\Users\nozi\Documents\giftproject\.env` locally. Set
   `TONAPI_API_KEY` to that token, and `TONAPI_ENABLED=true`. Keep
   `TONAPI_MODE=shadow`, `TONAPI_NETWORK=mainnet`,
   `TONAPI_BASE_URL=https://tonapi.io`. Choose `TONAPI_RPS_LIMIT` and
   `TONAPI_HOURLY_REQUEST_BUDGET` within the actual plan; defaults are conservative,
   not a statement about paid-tier capacity. Never send the token in chat.
3. Before enabling the continuous task, run the bounded smoke from the project:
   `.venv\Scripts\python.exe -m app.tonapi_probe`. It makes at most nine
   allowlisted reads, respects the durable budget and refuses to compete with
   an already running verifier. A missing key makes zero external calls.
4. Load configuration through the existing supervised runtime. Read
   `http://127.0.0.1:8001/tonapi/status` and `/tonapi/evidence`; review the sanitized
   smoke artifact. Use the existing supervised reload procedure, never a second
   collector or an additional uvicorn command.

## Preserved production settings

Validation: 100 train ticks, 24 validation ticks, two independent quality folds,
seven-day training span, two-day validation span, 5% baseline improvement and
existing interval gates. Freshness thresholds, purge, Telegram **200 RPC/hour**,
watcher **2/1/5** allocation, supervisor/autostart topology, official Getgems API,
append-only history and existing sale-label policy were preserved. No trading,
wallet, transfer, notification or live-money operation was introduced.

## Model and leakage matrix

| Target | Baseline | Challenger | Status |
|---|---|---|---|
| Future robust cohort ask | Persistence median | Existing CatBoost quantiles | Experimental until both quality folds pass |
| Same ask target, research | Same eligible baseline | Fixed L2 numeric linear, numeric ablations | Data/resource gated; no automatic selection |
| Official reported sale transition | Existing prevalence/coverage research | Existing held-out classifier/isotonic | Conditional research; not observed-listing execution probability |
| Execution probability | Unavailable | None activated | INSUFFICIENT_EXECUTION_LABELS |
| Time to sale | Existing censored survival research | None added | No invented uncensored outcomes |

Temporal regression coverage includes identity, attributes, market quotes,
Getgems claims, late TONAPI receipts, late transfer knowledge, target maturation,
fold purge and immutable history. Unsupported execution labels remain excluded.
Calibration and uncertainty are **PARTIAL**, not claimed validated probabilities.
Paper evaluation remains immutable hypothetical ask-proxy simulation with unknown
fees/FX preserved; an ML-directed automatic paper strategy was not added.

## Validation and live evidence

Exact final counts, latest runtime endpoints, closest-to-validation models and
TONAPI request/verification totals are saved in the accompanying JSON evidence.
See `ml-focused-validation*.json`, `ml-full-validation*.json`,
`ml-architecture-after*.json`, `ml-final-readiness.json`,
`tonapi-live-smoke-test.json` and `tonapi-integration-after.json`.
A skipped live TONAPI check must never be interpreted as authenticated integration.

Final validation: **1334 PASS / 0 FAIL / 1 SKIP** (optional Redis integration).
Focused learning/temporal/simulation/evidence checks: **189 PASS / 0 FAIL / 0 SKIP**.
Additional final temporal PostgreSQL checks: **15 PASS**; coverage/watcher
PostgreSQL checks: **19 PASS**. TONAPI contributes **22 passing cases** to the
full suite (18 transport/policy and four native persistence/queue cases).
Ruff: **PASS**. Mypy: **PASS**, 94 source files. PowerShell 5.1 parsing/ASCII,
actual read endpoints, offline recovery, counter provenance and GET allowlist:
**PASS**. The visible `Gift Radar - Live Monitor` window was observed with a
nonzero handle. Each of ports 8000, 8001 and 54339 had exactly one listener.

All ten monitor endpoints returned HTTP 200 after the coverage fix. Representative
live times: collector status 0.071 s; learning status 0.010 s; coverage 4.185 s;
identity 2.221 s; TONAPI status 0.022 s. Readiness is bounded but can be slower
under simultaneous training/test load (0.379–7.079 s observed). No timeout was
increased. New live models contain manifests; last completed cycle had 75 trained
scope/horizon models and zero validated. A subsequent cycle was still training.

Closest models in the bounded sample:

| Collection / currency / horizon | Total ticks | Fold train ticks | Fold validation ticks | Blockers |
|---|---:|---|---|---|
| 5832497899283415733 / TON / 1h | 40 | 18, 28 | 8, 10 | training/validation ticks and calendar |
| 5872744075014177223 / TON / 1h | 40 | 18, 28 | 8, 10 | training/validation ticks and calendar |
| 5895603153683874485 / TON / 1h | 39 | 17, 27 | 8, 10 | training/validation ticks and calendar |

Their respective model/baseline log-MAE pairs are 0.08126/0.07793 and
0.07388/0.06700; 0.22640/0.21488 and 0.29349/0.26770; 0.07410/0.06998 and
0.06354/0.05956. These immature examples are worse than persistence. They do not
justify promotion, and do not establish a final population performance estimate.

TONAPI live smoke: **SKIP — TONAPI_NOT_CONFIGURED**. External TONAPI requests: 0;
live verification candidates checked: 0; verified executions/prices: 0; 429/timeouts:
0. Ambiguous/unavailable live verification rates were not measured. No key was
printed. Final machine verdicts are in `ml-final-readiness.json` and
`tonapi-integration-after.json`.

## What now needs history and evidence

More independent UTC ticks, two mature purged validation windows, mature 24h
outcomes and stable coverage are needed. Additional calendar time cannot guarantee
baseline improvement. Strong on-chain receipts additionally need configured
access, confirmed NFT mappings and contract/trace evidence. Offchain events may
remain unverifiable on chain. Execution prices require evidence beyond attached
message value. Broader market regimes, strong execution labels and economic edge
remain unproved. These limitations are not reasons to lower thresholds.

`LEARNING_ENGINE_CODE_READY_NEEDS_HISTORY`

`TONAPI_CODE_READY_CONFIGURATION_REQUIRED`
