# Final narrow forensic pass — 2026-10-13

Verdict: `SYSTEM_OK_NEEDS_MORE_HISTORY`. This conclusion is limited to the two audited questions, not a claim of full market coverage or a validated profitable model.

## Independent Getgems execution evidence

| Cohort | Native population | Checked | Verified | Contradicted | Unavailable | Verification rate in sample |
|---|---:|---:|---:|---:|---:|---:|
| A | 210 | 30 | 13 | 0 | 17 | 43.3% |
| B | 21 | 21 | 7 | 0 | 14 | 33.3% |

A retains identity known in the original source observation; B uses independently verified late identity strictly for research. The sample is bounded and nonrandom: latest 20 on-chain + 10 off-chain in A, all 21 available late-resolved events in B. Rates must not be extrapolated to market-wide accuracy.

Proof requires an independently indexed Getgems NftPurchase action with status ok, exact provider transaction hash/LT in its trace, matching NFT address, a successful non-aborted raw nft_transfer to the action buyer, and matching event/transfer time within 60 seconds. An unrelated failed notification is not a failed sale. Ownership transfer alone is unavailable. Receipt source: unauthenticated read-only TonAPI event and trace endpoints; no Getgems credentials shared. 64 GET requests, paced, no 429. Indexed evidence is not a cryptographic light-client proof; execution price is not independently verified.

REAL_EXECUTION_GROUND_TRUTH_AVAILABLE = PARTIAL. Off-chain events lack independent native settlement proof (A: 10, B: 6). Other unavailable: A 7, B 8, lacking matching market-action/raw-transfer/reference linkage. Missing receipt is not contradiction. Per-event safe evidence and exact reasons are in the cohort files.

occurred_at/event_at, observed_at, ingested_at, checked_at and verified_at remain distinct. B additionally retains identity_verified_at. No receipt has been inserted into production, no historical label has been backdated, all learning_sale_label_eligible flags remain false. Production execution counts therefore need not change on the monitor.

Primary schema: https://github.com/tonkeeper/opentonapi/blob/master/api/openapi.yml ; Getgems contract reference: https://github.com/getgems-io/nft-contracts . Action classification can change, hence raw-trace corroboration is required.

## Source freshness attribution

Cutoff: 2026-10-13T02:13:05.816946+00:00. 237 historical cross-source gifts, 243 same-currency pairs. Selection is newest positive last-known listed state per gift/source/currency, not proof of current availability. Both observed_at and ingested_at must be at or before the cutoff. Freshness 900 seconds and skew 300 seconds unchanged.

Exclusive pair buckets: {"both_sources_stale": 226, "portals_stale_only": 9, "telegram_stale_only": 7, "tonnel_stale_only": 1}.

Pair breakdown: {"portals_telegram": {"both_sources_stale": 186, "portals_stale_only": 9, "telegram_stale_only": 2}, "telegram_tonnel": {"both_sources_stale": 28, "telegram_stale_only": 3, "tonnel_stale_only": 1}, "getgems_telegram": {"telegram_stale_only": 2, "both_sources_stale": 1}, "portals_tonnel": {"both_sources_stale": 11}}.

| Source | Candidates | Inside latest accepted scan | Outside | Stale quote while scope fresh | Min–max cycle gap, seconds |
|---|---:|---:|---:|---:|---:|
| telegram | 229 | 8 | 221 | 220 | 329.1–354.1 |
| portals | 205 | 2 | 203 | 203 | 319.5–344.4 |
| tonnel | 40 | 3 | 37 | 37 | 317.5–344.3 |
| getgems | 3 | 2 | 1 | 1 | 33.9–384.7 |

These source-specific subjects are gift/currency/source observations, not distinct gifts to sum across sources. Latest accepted scope scans are fresh and cycle gaps stay below 900 seconds, while retained individual cross-source quotes are old. All four sources: LIMITATION_NOT_BUG within this audit. Partial and capped scan surfaces do not guarantee a revisit of the same gifts. Page depth and continued availability of absent gifts are unproven; page_cap status by itself does not establish the cause. No fake executable spreads are emitted.

All p50/p75/p90/p95/p99/max age distributions, per-subject last-hour revisit counts, scope quality and recent cycle timing are preserved in the freshness evidence files.

## Runtime, learning and validation

API/identity/source-status/learning endpoints returned 200. One listener on 8000 (PID 8100), learning on 8001 (3828), native PostgreSQL (15524), visible monitor process 19384; no process restarts in this task. All four collectors report alive with fresh source data. Learning remains alive in paper mode.

Latest v2 readiness: 28 independent ticks maximum; training fold maximum 20/100, validation maximum 7/24, quality-sufficient folds 0/2. Maxima are across different dimensions and are not one validated model. Required train span 7 days and validation span 2 days remain unchanged. More chronological history is required, not lower thresholds.

Focused pytest: 203 passed, zero skipped, isolated native PostgreSQL integration enabled. Research verifier: 13 deterministic tests passed (transfer-only, mismatched time/hash/LT/buyer/market, missing trace, failed transfer, unrelated failed notification, causal artifact clocks). Known Pyrogram dependency warning. Production code unchanged, so a full pytest/Ruff/Mypy/PowerShell rerun was not required by this narrow task; their prior successful run is recorded in next-full-validation.json. No new success claim for those checks.

Unattended collection can continue with known nonfailure states Validated=0, Fresh spreads=0, PARTIAL scans and a large watcher backlog. This is current health evidence, not a guarantee against future connectivity or credential failures.

One next action: keep the existing local read-only collection running for another 24 hours, then remeasure history and coverage. The additional day is a checkpoint, not guaranteed sufficient ML history.

Evidence: execution-receipt-spike.json; execution-receipt-cohort-a.json; execution-receipt-cohort-b.json; source-freshness-attribution.json; source-freshness-age-distributions.json; cross-source-pair-funnel.json; final-system-diagnosis.json. All under docs/evidence; previous evidence preserved.
