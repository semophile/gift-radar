# Final Getgems-only runtime cutover вЂ” 2026-10-20

**GETGEMS_ONLY_CUTOVER_READY**

Cutover: 2026-10-20T12:55:48.122094+03:00. Verified through: 2026-10-20T13:26:41.945492+03:00. Actual observation: 30.90 minutes.

## Topology
Before: all four marketplace collectors reported alive; legacy ask learning/Flip/sales research, Telegram watcher, Fragment, canonical reconciliation and TONAPI were configured in the old production path. Source API and learning service each had one interpreter plus their launcher/supervisor; the private bot was separate.
After: API8000 has exactly `getgems` and `getgems_evidence`; service8001 has exactly `getgems_liquidity` (including its required native outcome path); bot8002 is ONLINE. One listener per service. No duplicate Getgems stack. PostgreSQL and backup tasks remain active. Getgems uses existing native collection/NFT addresses; no legacy collector is needed.
Paused/not scheduled: Telegram marketplace/Stars/XTR, Telegram official watcher, Tonnel, Portals, Fragment, discovery, canonical cross-market reconciler, old ask ML, legacy Flip and sales research, TONAPI. TONAPI is independent shadow verification and is not a dependency/gate of Getgems Liquidity v1.

## Exact configuration
- `GETGEMS_LIQUIDITY_ENABLED`: `False` в†’ `True`
- `GETGEMS_LIQUIDITY_SHADOW_ENABLED`: `True` в†’ `False`
- `TELEGRAM_ENABLED`: `True` в†’ `False`
- `PORTALS_ENABLED`: `True` в†’ `False`
- `TONNEL_ENABLED`: `True` в†’ `False`
- `FRAGMENT_RESEARCH_ENABLED`: `True` в†’ `False`
- `TELEGRAM_VALUE_INFO_ENABLED`: `True` в†’ `False`
- `SALES_RESEARCH_ENABLED`: `True` в†’ `False`
- `FLIP_RESEARCH_ENABLED`: `True` в†’ `False`
- `TONAPI_ENABLED`: `True` в†’ `False`
- Existing bot flags remain `FLIP_ALERTS_ENABLED=true`, `FLIP_ALERTS_GETGEMS_ONLY=true`, `FLIP_ALERTS_OUTCOME_UPDATES=false`.
Removed supervisor overrides forcing DISCOVERY_ENABLED and LEARNING_ENABLED true; `.env` is respected on subsequent starts. Existing tasks/supervisors were used for the controlled reload. A later API worker-only reload loaded the status projection; the original cutover boundary was preserved. No second configuration framework.

## Live rows after cutover
Counts use ingested_at in the exact cutover/end interval, not event timestamps.
| Source | New listing snapshots | New marketplace evidence |
|---|---:|---:|
| getgems | 11328 | 5263 |
| telegram | 0 | 0 |
| portals | 0 | 0 |
| tonnel | 0 | 0 |
| fragment | 0 | 0 |
Fragment SystemEvents: 0; Telegram value-info runs: 0; legacy learning artifacts: 0.

Last legacy observations before the boundary:
- telegram: observed 2026-10-20 09:55:42.191738+00:00; ingested 2026-10-20 09:55:43.762129+00:00 (last stored observation known at the exact cutover boundary).
- portals: observed 2026-10-20 09:54:33.919033+00:00; ingested 2026-10-20 09:54:34.188256+00:00 (last stored observation known at the exact cutover boundary).
- tonnel: observed 2026-10-20 09:54:31.762529+00:00; ingested 2026-10-20 09:54:32.251342+00:00 (last stored observation known at the exact cutover boundary).
- Fragment history is stored in SystemEvents, not canonical listings. Historical observations remain readable; post-cutover observation events are zero.
All sampled legacy history is still queryable. No production DELETE, TRUNCATE, DROP, purge, migration or history rewrite was executed.

## Native Getgems continuity
History watermark: `1792489829850` в†’ `1792491889385`; completed_through `1792489889850` в†’ `1792491949385`.
Stored provider history_sold rows: 11375 в†’ 11408. These are provider reports, not independently confirmed executions.
Liquidity cutoff: `2026-10-20T09:52:32.279166+00:00` в†’ `2026-10-20T10:26:21.233061+00:00`. New native liquidity cycles: 27; latest WATCH count: 0. Thresholds, calibration logic, offers/fees and SOLD semantics were not changed.
Native artifacts after cutover: `[{"version": "getgems-liquidity-v1", "kind": "cycle", "n": 27}, {"version": "getgems-empirical-calibration-v1", "kind": "cycle", "n": 1}, {"version": "getgems-liquidity-v1", "kind": "decision", "n": 448}]`.
Current listings and offer_quote records continue ingesting (see evidence by kind). Exact Getgems links remain validated at notification selection/delivery; source freshness rules remain in place.
Registry: 123 collections readable in the official native registry/calibration artifact. Registry refresh keeps its existing daily cadence; its previous successful refresh was not yet 24h old during this observation. No artificial refresh or new collector was launched.
Calibration read endpoint responds successfully. Its descriptive/insufficient-history status is preserved. Native outcome execution is retained in the liquidity worker and tested independently; with zero WATCH/control cohorts, live prospective research remains idle/INSUFFICIENT_HISTORY rather than inventing outcomes.
Normal scans remain partial/page-capped. Bot is Getgems-only and ONLINE; zero eligible candidates is allowed, no threshold weakening or fabricated alert was used.

## Resources (Windows working set as RSS analogue)
Measurements are observational, not a controlled benchmark. CPU before used three short samples; after used ten samples over about 41s without pytest. Shared PostgreSQL pages appear in multiple RSS values: the sum is NOT unique physical RAM. Getgems collector/evidence and API share one interpreter, so no separate collector RSS exists.
| Metric | Before | After |
|---|---:|---:|
| system_ram_used_GiB | 12.11 | 13.29 |
| cpu_mean_percent | 8.0 | 4.6 |
| postgres_sum_rss_MiB | 10891.7 | 2639.0 |
| postgres_process_count | 39 | 29 |
| api_and_getgems_rss_MiB | 372.0 | 113.6 |
| liquidity_or_legacy_worker_rss_MiB | 305.9 | 187.5 |
| bot_rss_MiB | 35.6 | 34.2 |
| free_disk_GiB | 48.13 | 47.54 |
Pagefile before: `[{"AllocatedBaseSize": 19018, "CurrentUsage": 4467, "PeakUsage": 9084}]`; after: `[{"AllocatedBaseSize": 19018, "CurrentUsage": 4890, "PeakUsage": 9084}]` (MB).
Production DB: 22.052 в†’ 22.100 GiB.
API RSS and old-worker replacement RSS fell, but total Windows used RAM increased over these unmatched samples; no net whole-computer memory saving or small-VPS fit is claimed. No PostgreSQL memory tuning performed.

## Monitor / tests / safety
Visible monitor was reloaded through its existing single-instance launcher. Native view shows Getgems flow, SOLD, history clocks, offers, candidates/WATCH, native outcomes and bot. Legacy sources/watchers/ML are PAUSED, not ERROR/STALE; they are excluded from primary endpoint requirements. Historical endpoints remain available.
Full pytest: **1689 passed, 1 skipped**, two existing warnings, 225.67s. Focused PostgreSQL suite: **42 passed**. Lifecycle/native outcome/PowerShell monitor focused tests: **5 passed**. Ruff PASS; Mypy PASS (130 files); Windows PowerShell 5.1 monitor smoke/parser PASS. Test DB was the dedicated *_test database; production history was not cleared.
Backup/WAL file SHA256s and task enabled states are unchanged. No new restore drill, WAL/backup deletion or PostgreSQL recovery change in this task. The pre-existing RESTORE_FAILED/offsite-capacity warning remains separate and is not declared repaired by this cutover.
PAPER ONLY remains active. No wallet, transfers, live trading or autobuy. Provider SOLD remains separate from independent execution evidence.

## Rollback
Previous non-secret flags are retained in `.local-runtime/getgems-cutover/previous-flags.json`. Restore those flags and reload the existing collection/learning supervisors; no DB restore, schema change or history import is needed.

Final link smoke: 10/10 current native quotes resolve through the existing browser-verified Getgems collection/item route. No display-name join or new URL format was introduced.
Last pre-cutover Fragment observation: 2026-10-20 09:35:05.773116+00:00; ingested 2026-10-20 09:35:05.774075+00:00.
Estimated reduction across the three application interpreters in these samples: 378.2 MiB RSS; excludes PostgreSQL shared RSS and does not imply net whole-system RAM saving.
