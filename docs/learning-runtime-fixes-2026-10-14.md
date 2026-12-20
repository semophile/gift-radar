# Learning clocks, read performance and monitor fixes

## Diagnosis

The worker was not stopped for two hours. At 20:54 MSK its last completed cycle
was 20:42, with 49 experimental/validated scope counts, zero validated scopes and
no scope errors. New worker/model/forecast records continued arriving. The monitor
displayed unknown counters because training events do not contain cycle totals.

The completed cycle reported 1548 processing-stale skipped forecasts. Scope
discovery joined all historical snapshots, and later scopes reused the cycle's
old cutoff for current frames. Database reads also grew expensive: forecast API
timed out after 10 seconds; collector-status took 18.92 seconds; coverage timed out.

## Changes

- Scope discovery uses a correlated EXISTS, preserving observation and ingestion
  clocks and verified collection aliases, rather than expanding snapshot history.
- Each prediction scope starts with current data. If training or processing ages
  those frames, they are refreshed. Training examples, labels and model cutoff
  remain frozen at the original cycle time. Per-frame freshness checks still reject
  stale data; thresholds, quality requirements and fees/FX assumptions are unchanged.
- Forecast replay checks fetch a bounded batch of IDs (bounded by unchanged cohort
  capacity), rather than loading entire artifacts one at a time. IDs and skip
  semantics are unchanged; historical artifacts are not overwritten.
- Learning status adds dated last-completed counters, respecting both as-of clocks.
  Monitor labels their completion time separately from the current event. It does
  not claim those counts describe current training progress.
- Coverage reads the last two observations per immutable listing currency through
  LATERAL/index lookups, preserving prior price, complete/partial scan logic and
  the explicit no-silent-sampling capacity refusal.
- Source status computes last ingestion and last observation independently using
  ordered LIMIT 1 reads, preserving late-observation and historical cutoff semantics.
- Concurrent migration `f1132026a0401` adds chronological learning and observation
  clock indexes. Applied to native live and dedicated test PostgreSQL, without
  clearing or rewriting history.

## Measured runtime evidence

After migration, `/learning/forecasts` returned 200 in 0.01 seconds and source status
returned 200 in 0.18 seconds. Ten latest forecasts had recording delays of about
2.9–3.1 seconds from their frame as-of. Coverage's old state query exceeded a
25-second statement limit; its replacement read 48426 states in 7.07 seconds under
cold/load conditions and about 2.01 seconds after warming. Coverage remains subject
to database load; no timeout was removed and no incomplete result is claimed complete.

All source workers remained alive and their data was fresh. Existing supervisors
recovered one worker per port; PostgreSQL/autostart and marketplace credentials
were unchanged. RPC budget remains 200, allocation remains 2/1/5. Monitor was
reopened visibly in Windows Terminal with title Gift Radar - Live Monitor.

Evidence files: `evidence/coverage-lateral-benchmark.json`,
`evidence/coverage-query-profile.json`, timestamped `learning-freshness-live-*.json`,
`learning-stall-*.json` and `learning-cycle-summary-*.json`.

## Verification and limits

Relevant tests: 52 passed, one optional Redis integration skipped; Ruff PASS;
Mypy PASS (89 source files). PostgreSQL regressions cover delayed settlement,
frozen training cutoff, as-of completed counters, late observations with independent
source clocks, coverage capacity/both clocks, and unchanged source snapshot history.
PowerShell 5.1 tests cover ASCII parsing, dated training counters, offline recovery
and read-only endpoint use.

Final full pytest: **1301 passed, 1 skipped** (optional Redis integration), existing
Pyrogram deprecation warning. Ruff PASS; Mypy PASS (89 files). Results are in
`evidence/learning-freshness-final-full-validation.json`.

At 21:29 MSK, after the test load ended: learning status 200/0.04s, forecasts
200/0.01s, coverage 200/2.75s, source status 200/0.05s. All four collectors were
alive with fresh data. Ten latest forecasts had 2.4–11.5s recording delay. Complete
PowerShell 5.1 parsing/live/synthetic/offline tests passed. Latest completed counters
remain dated 20:56 MSK (74 trained, zero validated); the new cycle is still running.
No claim that its final stale-skip total or model quality has already improved is made.

Validated remains zero; these fixes do not promote a model or establish profitability.
Forecasts remain ask proxies, confirmed transaction history is limited, markets are
partial, and Fragment identity remains unverified. No trading or wallet operations.
