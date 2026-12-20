# Getgems notifications and WAL recovery fix — 2026-10-20

## Notifications deployed

The private bot had remained in legacy mode while the native Getgems liquidity
engine ran in shadow. Scheduled outcome horizons generated replies even when the
listing outcome was unknown. The supplied conversation export shows that problem.

Local configuration now sets `FLIP_ALERTS_GETGEMS_ONLY=true` and
`FLIP_ALERTS_OUTCOME_UPDATES=false`. This is a bot-only switch: it does not change
global strategy thresholds, collectors, fees, verification rules, or erase history.
The existing bot supervisor reloaded its single worker. Live status reported
`ONLINE`, `product_mode=getgems_liquidity`, no last error.

Only native Getgems WATCH/HOT_FLOW decisions are selected after the mode activation
cutoff. Exact source-asset URL and freshness validation remain required. Pending
legacy alerts and disabled followups are suppressed at delivery too. Legacy
tracking is paused; immutable original alerts and evidence remain preserved.
Native outcome research remains stored without unsolicited followup messages.

New alerts include current ask, available provider SOLD/buyer/comparable metrics,
reference price when known, observation timestamp, and the exact listing URL in
both text and an open-only Getgems button. No URL is fabricated. SOLD is still
provider evidence, not independently confirmed execution. No trades are performed.
No sample WATCH or artificial opportunity was sent to the user.

## WAL diagnosis and repair

The failed clone stopped at `6A/5A026000`: its streamed segment had an empty page
after the base backup end (`6A/598EC178`). The restore helper skipped any segment
already present in the clone, even if a later completed archive existed locally.
The completed archived segment has a valid page at the original failure offset.

The helper now prefers a completed local archive over a streamed copy, validates
gzip through EOF, and atomically publishes output only after successful decoding.
The original streamed fallback is retained when no completed local archive exists.
A live read-only smoke restored the real 16 MiB segment and native `pg_waldump`
successfully parsed a record at the original failed LSN. Sanitized receipt:
`docs/evidence/wal-restore-fix-2026-10-20.json`.

## Explicit remaining limitation

The full cluster restore was retried, but extraction created severe disk contention
(observed queue 57) and connection timeouts. Only that temporary extraction and the
competing broad test run were stopped; source PostgreSQL and collectors were not
stopped. The incomplete derived clone was removed under its backup mutex.
Full cluster restore/offsite advancement is NOT claimed verified. Old WAL-chain
retention remains blocked until a complete real restore and new offsite proof.
Do not delete source WAL, tables, or the current recovery chain manually.

Failed drills now clean only their stopped derived clone with path/link/PID guards,
preserve source archives and external logs, record RESTORE_FAILED, and are excluded
from automatic maintenance retries. Maintenance correctly releases its physical
mutex, and disk status reports RESTORE_FAILED instead of indefinitely VERIFYING.

The redundant raw streamed `pg_wal.tar` (2,449,623,552 bytes) was removed only after
the gzip decompressed SHA256/size matched its immutable raw receipt and the raw
file hash also matched. The compressed source archive remains intact.

## Validation

Targeted PostgreSQL notification tests: 22 passed. Unit notification tests: 72
passed before the final additional cleanup cases; final focused cleanup/restore/
native notification group: 21 passed. Ruff PASS, Mypy PASS (130 files), PowerShell
maintenance parser PASS. A broad pytest was interrupted after connection errors
during restore contention; a clean sequential retry is recorded separately in
`.local-runtime/getgems-bot-wal-final-pytest.log`: **1683 passed, 1 skipped,
2 pre-existing warnings in 232.47 seconds**. The retry completed successfully
after temporary extraction was stopped. API/learning/bot ports each had one
listener; all four collectors reported alive and not stale at final inspection.
Free disk space at that inspection: about 49.1 GiB.

Rollback of notification routing: restore the two FLIP_ALERTS settings and reload
only the existing bot worker. No DB restore or collector restart is required.
