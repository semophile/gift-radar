# Status read hardening and FLIP input diagnostics

Scope: GET read models, a measured lookup index and safe operational diagnostics only. No trading, gate changes, RPC changes, database reset or Docker operation. No new dependency.

## Measured cause

The identity status reader performs an exact latest-subject aggregation over approximately 2.04 million historical identity events. EXPLAIN ANALYZE observed an index-only scan using ix_identity_subject_latest; total roughly 2.24 seconds. The fresh cross-market ask reader took about 0.04 seconds and returned no pairs. The earlier hypothesis that fresh-pair selection dominated the request was rejected.

Coverage has a separate expensive exact summary over roughly 69,218 current listing states. Under concurrent collection/learning/test IO, a 4MB work_mem experiment exceeded 10 seconds; 16MB completed at 6.83 seconds and 32MB at 7.86 seconds, still spilling temporary blocks. These sequential measurements are load-dependent, not a controlled proof that increasing memory improves latency. No PostgreSQL global/session production memory configuration was changed.

A production FLIP cycle at 2026-10-15T18:54:26Z recorded DB_STATEMENT_TIMEOUT in collection_context after 5023 ms. It saved 20 decisions: 19 QUOTE_STALE rejections and one INPUT_UNAVAILABLE. This is a database input failure, not a market label, missing sale or evidence of model degradation. The historical generic failures cannot be retroactively assigned this cause.

The same-context read-only reproduction returned 4303 quotes and 957 provider facts. The baseline per-listing/currency snapshot lookup took 2.355 seconds; the remaining individual queries were below 0.16 seconds. The old lookup index began with listing_id and clocks but lacked currency. A new covering index places listing_id/currency before the descending clocks, with id/price/status/run_id included. Migration f1152026a0301 creates it CONCURRENTLY, leaving the old indexes and history intact. This also supports coverage's last-two-snapshots lookup. No filter on mutable listings.currency was added, preserving historical currency transitions.

## Changes

- Current identity and coverage status use isolated process-local, single-flight read caches, maximum age 60 seconds from computation start. Coverage status/collection pages reuse the same complete cached model and deep-copy before pagination.
- Migration f1152026a0301 adds ix_listing_currency_latest for the measured as-of lookup. It changes access cost, not accepted evidence or historical selection.
- Original as_of is retained, cache age/TTL are explicit. Explicit historical as_of bypasses the cache and retains both knowledge clocks. No partial result or truncated history is cached as complete.
- Each reader waits at most 6 seconds. A shared read can finish independently within a 15-second total deadline and existing SQL deadlines. A disconnected/timed-out client cannot cancel the sole shared calculation or cause replacement query storms.
- Failed reads have a 5-second retry cooldown. Expired snapshots are never used as error fallback. No driver exception, SQL parameters or source responses are stored in the cache diagnostics.
- FLIP failed decisions retain INPUT_UNAVAILABLE and an operational diagnostic containing an allowlisted code, stage and elapsed_ms. Cycle summaries aggregate codes/stages. The decision gates, candidate rotation, scoring, thresholds and 5-second DB statement timeout are unchanged.
- Visible monitor names unavailable core read endpoints, displays cached status as_of/age, and shows safe FLIP failure codes. It continues to retry rather than painting unavailable results green.

## Runtime and verification

Existing supervisors were retained, with controlled replacement of their owned API processes only. One listener per service; PostgreSQL PID 3116 unchanged. No additional collector was started. Existing autostart and .env were not modified. Visible monitor was replaced once to load the presentation changes.

Focused PostgreSQL/unit suite initially: 40 PASS. Final suite and live measurements are recorded in the companion evidence receipt after completion. PowerShell 5.1 parse/ASCII/offline recovery/named failures/cache age regressions: PASS.

The remaining cold-query IO limit is explicit: caching reduces duplicate load, but is not a materialized database projection and does not guarantee every cold status read completes within the monitor wait. A 503 during computation remains a real unavailable status; a ready cache retains its measured cutoff. Further query/projection redesign should use the measured production plans rather than relaxing model thresholds.

Evidence:
- `docs/evidence/runtime-check-20261015-1849.json`: pre-change endpoint checks.
- `docs/evidence/read-status-live-after.json`: final endpoint/cache measurements.
- `docs/evidence/read-status-flip-diagnostics.json`: sanitized production cycle/error proof.
- `docs/evidence/read-status-hardening-final.json`: test and deployment receipt.


## Final verification receipt

- Full suite after test database migration: **1476 passed, 1 skipped**, 720.95 seconds.
- Final focused cache / PostgreSQL checks before the index migration: **42 passed**; final full suite covers the new index/head as well.
- Ruff: **PASS**. Mypy: **Success: no issues found in 121 source files**.
- PowerShell 5.1 mock/parse/render/recovery regressions: **PASS**. Full live monitor completeness: **PARTIAL**, retained as a real cold-read limitation.
- Index valid/ready and migration head verified live. New index used by EXPLAIN. Same-cutoff context counts remain 4303 quotes / 957 facts. Baseline lookup measured 2.3553 -> 1.1033 seconds; other query times varied under IO, so this is not an end-to-end speedup guarantee.
- Post-index FLIP cycle and final endpoint snapshot are recorded in the companion JSON; thresholds and RPC 400/hour unchanged.

Final sanitized receipt: [read-status-hardening-final.json](evidence/read-status-hardening-final.json).

Final live check at 2026-10-15T19:20:18.303063+00:00: identity and coverage HTTP 200; repeated reads approximately 0.004 / 0.009 seconds. All four collectors alive, bot ONLINE, latest FLIP cycle errors=0. This does not erase the earlier under-load unavailable reads or prove sustained reliability.
