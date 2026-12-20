# Gift Radar: controlled reverse handover, 2026-10-16

Status: WINDOWS PRODUCTION VERIFIED, WITH READ-MODEL/BACKUP LIMITATIONS.
Do not use this document as authorization to resume VPS workers.

## Discovered topology and source of truth

The authoritative database was PostgreSQL 17.11 `gift_radar` on VPS 1
(`VPS1_HOST`). That host ran the collector/API, Telegram marketplace watcher,
Getgems evidence/visual enrichment, Fragment observer and private Telegram bot.
VPS 2 (`VPS2_HOST`) ran learning, sales research, Flip and TONAPI using an
encrypted SSH connection to the same database. It did not contain a second Gift
Radar database. An unrelated shop on VPS 2 is outside this handover.

Windows application workers were stopped and guarded; its old `gift_radar`
database was a frozen predecessor. It is retained, not merged with newer data.
The unrelated PostgreSQL service on Windows port 5432 is untouched.

## Frozen handover point

Application services were stopped in order: bot, secondary learning/Flip/TONAPI,
DB tunnel, then collectors/watcher/Fragment. Cutoff: **2026-10-16 12:59:59 UTC
(15:59:59 Europe/Moscow)**. The final repeatable-read manifest was taken at
13:00:15.787330 UTC and found zero other application client connections.

Final source: 14,137,120,435 database bytes, 3,242,945 listing snapshots,
47,492 canonical gifts, 39 public tables, Alembic head `f1152026a0301`.
Full native PostgreSQL custom archive, no table exclusions:

- Bytes: `1512123128`.
- SHA-256: `742e93893ff96dbcb58888ea9ca500a1b4f14c2e824cf4e1ac979ee8684d8cb7`.
- Archive listing and encrypted transfer verification passed.
- VPS copy: `/var/lib/postgresql/gift-radar-reverse/vps-final.dump`.
- Windows copy: `.local-runtime/reverse-handover/vps-final.dump`.

The old Windows database also has an independent readable full archive:
`.local-runtime/reverse-handover/windows-frozen-20261016.dump`,
1,187,679,741 bytes, SHA-256
`5238bd33e99f5804fefdbda4c0cd602c429bf3e6c718a7ecbb9402dc22275178`.
Its database remains intact. Both sets of rollback artifacts are retained.

## File state and configuration

All 121 application Python files matched across Windows and both VPS releases.
No analytical semantics, source adapters, model policies, RPC budgets or evidence
rules were changed. A subsequently detected worker lock collision is documented below.

The authoritative visual cache contains 1,080 content-addressed files,
169,145,836 uncompressed bytes. Each filename is checked against the SHA-256 of
its content. Secondary VPS has no additional visual cache. Cache files belong
outside market snapshots. Delivery/poll offsets, outbox deduplication state,
source rate/cooldown checkpoints, visual cursor and Flip rotation state are
stored in PostgreSQL and travel with its complete backup.

The live primary environment differs from the frozen local environment only in
`DATABASE_URL` and `REDIS_URL`. Credentials are not recorded here. New local DB
target: `127.0.0.1:54339/gift_radar_windows_20261016`, separate from the old database.
The handover guard stays enabled until exact restore verification succeeds.

## Windows resources and availability

Intel Core i5-11400F, 6 physical / 12 logical cores; 17,055,735,808 physical RAM
bytes; ADATA SU750 SSD. Approximately 164 GB free before restoration.
The project uses its existing native PostgreSQL 17.11 on loopback port 54339,
not Docker. APIs use loopback ports 8000–8002.

The active power plan originally slept after 900 seconds on AC. Its settings
were saved in `.local-runtime/reverse-handover/power-before.txt`; AC idle sleep
and hibernation are disabled, screen and battery settings are unchanged.
User-logon autostart requires the user to log into Windows after a reboot.
Manual shutdown, forced sleep or power failure still interrupts this PC.

No native Redis server was installed on Windows. Inspection confirms the app
uses Redis for `/health/redis` only; collection and persisted worker/outbox
state use PostgreSQL. Do not report that optional health check as healthy.
No Docker or new third-party Redis binary is introduced by this migration.

## Backup policy

`scripts/backup-local.ps1` runs the full native compressed DB backup and a
hash-verified visual cache archive. A current-user task, `Gift Radar Native Daily
Backup`, runs daily at 03:00 local time and starts a missed run when available.
It requires an interactive user session and never removes old archives/history.
Archives and safe receipts live under `.local-runtime/backups/`, which is ignored
by Git. Archive readability is checked; a daily archive is not advertised as
restore-tested until an actual restore is performed.

WAL archiving/incremental recovery is not configured. Nominal full-backup RPO is
up to 24 hours when the daily task succeeds; it is longer if a task is missed.
The backup destination is currently the same SSD. A separate/offsite encrypted
destination and an explicit, reviewed retention/disk-capacity policy are still
needed. No automatic observation or backup deletion was configured.

Planned next backup tier, not enabled by this handover: choose a separate encrypted
destination, test non-overwriting WAL archival, then take a physical base backup
with native `pg_basebackup` and keep its continuous WAL chain. Restore a trial copy
on an isolated loopback port before claiming PITR. Logical `pg_dump` archives cannot
be replayed with WAL; see the [PostgreSQL 17 PITR documentation](https://www.postgresql.org/docs/17/continuous-archiving.html).
Until that is provisioned, no hourly/incremental recovery guarantee is made.
Suggested retention design is seven daily fulls and four weekly recovery points
on separate storage, subject to measured capacity and explicit approval before any
backup pruning. This is a design only: no backup or market-history deletion occurs.

## Rollback and ownership

VPS app services are disabled and protected by an absent
`/etc/gift-radar/enable-vps-production` marker. Primary local-learning also has
its existing absent `/etc/gift-radar/enable-local-learning` guard. PostgreSQL,
Redis, Caddy and the shop were not disabled or deleted.

Before Windows writes any new production data, an unsuccessful restore can be
abandoned with Windows workers still blocked and the unchanged source resumed
under one deliberate owner. **After Windows writes new data, never just restart
the frozen VPS workers.** Stop Windows writers, take a new full authoritative
Windows backup, restore it into a separate clean VPS target, verify counts/clocks,
immutable artifacts and cache, change ownership guards, and only then resume one
VPS production runtime. Preserve all archives through that verification.

There is no automatic failover between independent writable database copies.
Historical delivery state must be preserved during either direction of handover.

## Validation

Pre-start isolated checks: pytest 1,483 passed, 1 skipped, one pre-existing
Pyrogram deprecation warning; Ruff PASS; Mypy PASS (121 app files).
PowerShell 5.1 parsing and monitor offline/online/partial/counter regressions PASS.
These tests did not use the production restore target.

Final restore, live ingestion and a completed learning cycle are verified below.
The collection gap during the controlled migration is not claimed to be gap-free
observation coverage.

## Restore and initial live verification

Exact restore comparison PASS for all 39 public tables, all recorded clock maxima,
latest row IDs, Alembic head and index/constraint validity. No invalid indexes or
unvalidated constraints. `.local-runtime/reverse-handover/restore-verification.json`
contains the comparison receipt; source and restored database manifests are retained.
All 1,080 visual files passed SHA-256 verification. A read-only call reused an
existing visual descriptor without creating a new artifact.

Collectors restarted at 13:36:58 UTC. First observations on Windows:
Getgems 13:37:11.800002, Portals 13:37:12.270836, Tonnel 13:37:12.336327,
Telegram 13:37:25.966255 UTC. This introduced approximately 37 minutes of downtime
between the writer cutoff and first resumed observations. Those unobserved minutes
cannot be recovered by this migration. No loss of already-recorded history was detected.
All four first scans finished with their existing partial semantics; Tonnel retained
`malformed_records`. New Telegram value polls and new image assets/descriptors were saved.

PostgreSQL resource changes: shared_buffers 128 MB -> 1 GB, work_mem 4 MB -> 8 MB,
maintenance_work_mem 64 MB -> 128 MB. Unchanged: effective_cache_size 4 GB,
max_connections 100, max_parallel_workers 8, per-gather workers 2,
effective_io_concurrency 0, WAL level replica, archive_mode off. Numerical libraries
remain limited to one thread. Windows learning priority is BelowNormal; no Linux
CPU quota or cgroup memory ceiling is imposed on Windows. Collection stays Normal.

Cold/warming GETs before/after the buffer restart (seconds): coverage 5.329 -> 2.364
(HTTP 200); sales 1.311 -> 1.176 (200); Getgems 0.433 -> 0.158 (200);
identity 6.012 -> 6.011 (503). Under concurrent workers/test IO, coverage can still
return 503. Do not describe all read models as fixed. No status timeout was increased
or analytical threshold lowered to hide the remaining failures.

Read-only Windows DB microbenchmark at 13:39 UTC: transaction median 1.50 ms;
fresh candidate selection 0.025 s; three contexts 0.490/0.276/0.565 s with
3352/1948/1547 quotes. Earlier secondary-VPS DB tunnel transaction median was
183.68 ms and contexts 5.347/3.426/1.348 s. Cache state, time and selected quotes
differ: this is not a controlled full-cycle speedup or a quality/returns claim.

## Necessary runtime concurrency correction

Live PostgreSQL locks exposed a pre-existing collision: sales research held a
session advisory ownership lock `719306011`, also used by `persist_learning` as
its artifact write mutex. A learning write was observed waiting on that owner.
Sales research ownership now uses the distinct `719306012` key and an AUTOCOMMIT
guard connection. Its long audit no longer pins a database transaction or blocks
unrelated learning appends through the same lock number. Model code digest inputs
and validation/valuation semantics are unchanged; no migration is needed.

A PostgreSQL regression parks a real sales worker while another session appends
a learning artifact and verifies that the owner has no open transaction. Only
the Windows learning service was restarted to load the correction. Collectors and
the private bot remained running; previous incomplete/error artifacts were retained.

The first local Flip cycle recorded three collection-context DB timeouts, represented
as INPUT_UNAVAILABLE, rather than invented values. TONAPI initially recorded a worker
error and subsequently recovered to SHADOW_RUNNING. The bot recovered to ONLINE;
a live allowlisted getMe call succeeded without sending any artificial market alert.
No historical WATCH resend was observed in the delivery ledger after handover.

## Completed cycle and singleton proof

After the lock correction, the learning interpreter started at 13:46:39.945883 UTC
and completed a normal cycle at **13:57:18.658812 UTC (16:57:18 Moscow)**: 638.713
seconds, 132 scope/horizon results, no scope errors. It saved 3,841 experimental
shadow forecasts, 333 persistence forecasts and 200 evaluations (192 available,
8 unavailable), skipping 125 already-persisted forecasts. Existing current model
reports were reused: 121 experimental, zero validated. No fitting was forced;
the configured retraining period remains 21,600 seconds. This cycle does not
benchmark a full scheduled model fit or establish stronger predictive accuracy.

Recent VPS waiting-event intervals were approximately 9.8, 10.3, 14.2, 32.0 and
19.2 minutes, including the 60-second poll delay. Different inputs, fitting due
times, warm caches, and the now-corrected lock collision prevent a controlled
speedup claim. The observed local completed cycle confirms functional continuity.
The existing `worker_alive` field uses persisted event age, not an OS heartbeat.
It can temporarily be false during long cycles while forecasts/evaluations are
still being saved. Verification also checks the interpreter, ownership lock and
new artifacts; this handover does not change that liveness heuristic.

Learning peak working set observed after that cycle: 326,868,992 bytes (about
312 MiB); collector peak 451,756,032 bytes; bot peak 93,986,816 bytes. At 13:59 UTC
about 7.74 GiB physical RAM was free. Learning had consumed 23.19 CPU-seconds over
approximately 745 wall-seconds (about 3.1% of one logical CPU, 0.26% of all 12).
The workload was primarily waiting/reading, not a CPU-saturated fit. System-wide
pagefile use was 4,522 MiB versus 2,582 MiB before workers; this includes other
Windows applications and is not attributed exclusively to Gift Radar. File/page
fault counters also include database file reads and do not prove pagefile thrashing.
No additional model-fitting parallelism was enabled on this evidence.

Windows loopback API owners after verification: collector interpreter 1116,
learning interpreter 14716, bot interpreter 6408. Each has one Windows venv
launcher parent; those launchers are not additional runtimes. Exactly one listener
owns each of 8000, 8001 and 8002. Supervisor-owned PIDs/start times and PostgreSQL
advisory ownership are inspected, not just counts of `python.exe` processes.
One collector instance constructs the shared Telegram adapter used by its watcher.

Both VPS hosts were inspected again: **zero Gift Radar application processes**;
all corresponding application units inactive/disabled, MainPID 0. The secondary
DB tunnel is also inactive/disabled. Neither VPS runs another marketplace session.
The original VPS databases, source archives, caches and code releases remain.
The unrelated shop/Caddy/infrastructure are untouched. A rollback must deploy the
current Windows code correction as well as the newest authoritative DB.

Four current-user Startup shortcuts were verified: Read Only, Learning, Alerts,
Live Monitor. There are no duplicate Gift Radar startup shortcuts. The visible
Windows Terminal window is titled `Gift Radar - Live Monitor`; its API is local,
not the old SSH wrapper. Closing it only closes the monitor. PowerShell 5.1 parsing
and the existing monitor regression smoke passed; no OS reboot was performed.

## Final application checks and limits

After the concurrency correction: **pytest 1,484 PASS / 1 SKIP**, one existing
Pyrogram deprecation warning, 753.85 seconds under concurrent production load.
PostgreSQL integration tests used `gift_radar_test`, never production. Ruff
`check app tests migrations` PASS; Mypy `app --follow-imports=silent` PASS for
121 files. New backup Python script lint and all PowerShell 5.1 parsing PASS.

The final observed Flip cycle was OK with 20 decisions, zero errors, zero paper
entries. Earlier timeout decisions remain immutable. TONAPI SHADOW_RUNNING and
the private bot ONLINE; real getMe authentication passed. Existing tests exercise
onboarding, `/status`, `/performance`, callbacks, exact current open-only links,
identity/staleness suppression and durable delivery deduplication. User-interface
commands/buttons were not manually sent/tapped from the human Telegram account.
No artificial WATCH was sent for this handover, and no historical WATCH resend
was detected. Provider SOLD/transfers remain separate from verified executions;
zero sale-label creation is not disguised as a successful sale model.

Getgems evidence returned PARTIAL after initial DEGRADED state. Its previous
15-second bounded late-identity query allowance is retained, not blindly lowered;
the reconciliation statement itself was not separately timed in isolation.
Coverage returned 200 in 0.056 seconds in a warm final sample but has intermittent
6-second failures under concurrent IO. Identity status still fails and requires
query/index investigation; the stronger CPU did not cure it. No verification or
freshness requirements were weakened to force a successful response. Native
Redis health remains unavailable; no collected/persistent state depends on it.

Confirmed invariants: NO history loss detected in transferred recorded data;
NO database merge; NO duplicate collectors; NO concurrent Gift Radar Telegram
marketplace sessions; NO thresholds lowered; NO evidence policy weakened;
NO live trading; NO autobuy/autosell; NO wallet/transfer operations.

Sanitized before/final/restored manifests, runtime measurements and logs are under
`.local-runtime/reverse-handover/`. Public sanitized receipt is saved alongside
this document under `docs/evidence/windows-reverse-handover-2026-10-16.json`.

## Closing verification at 22:34 Moscow

Windows continued running for almost six hours after restart without another
application restart. New observations since the frozen source manifest:
Getgems 133,875; Portals 27,064; Telegram 49,974; Tonnel 24,745; total **235,658**.
Thus at this observation cutoff there were 3,478,603 snapshots across both the
preserved history and resumed Windows collection. Latest source timestamps were
22:32–22:34 Moscow, with all latest scans PARTIAL and no latest FAILED scan.

Local learning saved 48,451 forecasts, 21,000 evaluations and 156 model artifacts
over that window; artifact counts include reports, not necessarily successful
fits. Its latest completed cycle was 22:33:47 Moscow; current experimental model
count 124, validated zero. Later scheduled fitting proceeded naturally, without
forcing the six-hour fitting schedule or relaxing validation. These counts do
not demonstrate improved predictive accuracy or trading profitability.

Flip's latest cycle: OK, 20 decisions, zero input errors, zero entries. TONAPI
SHADOW_RUNNING; Fragment remains public/unverified; bot ONLINE. The delivery
ledger contains one genuinely new SENT ALERT and two followups after handover,
and zero resends of a pre-handover WATCH. Telegram watcher saved 900 new value
polls. There are also 276 new image assets and descriptors.

Both VPS hosts were re-inspected: application process lists empty, application
units inactive/disabled with MainPID 0. All three Windows interpreter PIDs remain
the verified 1116/14716/6408, with one listener per port; monitor window remains
visible. Approximately 7.65 GiB RAM was free; learning cumulative peak working set
741,670,912 bytes (about 707 MiB), current 497,389,568 bytes. System pagefile usage
had fallen to 2,642 MiB (peak 4,659 MiB). No sustained RAM shortage is established
by these samples. Identity status still returned 503 at 6.008 seconds; coverage
200/0.009 s, sales 200/1.251 s, Getgems 200/0.169 s.

The first routine Windows full backup completed at **17:11:39 Moscow**:
`.local-runtime/backups/20261016T135910Z.dump`, 1,517,430,222 bytes, SHA-256
`588b753250caf5802d786a41f29aefb3e5174a46ab19b25f2941d6c93cf88843`.
Its archive listing passed; the accompanying visual archive has 1,104 individually
verified files and SHA-256 `2391122c4369838baa5a094c6e6465fd5c34c70c591a271a01cdf06c6511a1d3`.
The nightly backup itself has not been restored into another database; its receipt
explicitly says `restore_tested=false`. The separate migration archive was fully
restored and exactly verified, as described above. The next daily task is 03:00
local time. Both original source backups remain independently preserved.

Read-only EXPLAIN-only plans were saved for identity totals and the existing
Getgems late-identity selection in `.local-runtime/reverse-handover/query-plans.json`.
Identity totals uses an Index Only Scan plus CTE scans, sorting and aggregates;
Getgems selection includes joins, scans and temporal subqueries. These are planned
nodes, not ANALYZE/buffer measurements or proof of a single causal bottleneck.
No query, identity policy, or timing threshold was changed based on those plans.

Final verdict: **WINDOWS_PRODUCTION_HANDOVER_COMPLETE_WITH_LIMITATION** — identity
status and intermittent read-model timeouts remain; optional Redis health is
unavailable; backups are local-only without configured WAL/offsite recovery.
