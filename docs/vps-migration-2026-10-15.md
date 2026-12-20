# Gift Radar: Windows -> Ubuntu VPS, 2026-10-15

Historical deployment report. Superseded on 2026-10-16 by the controlled
[reverse handover to Windows](windows-reverse-handover-2026-10-16.md).
VPS application services are now stopped/disabled; do not resume their frozen database.

## Scope and safety

The existing paper/read-only application is transferred without changing model thresholds,
source verification rules, RPC budgets, or marketplace adapters. Collector, Telegram sales
watcher, learning/research, Flip paper analysis, TONAPI shadow verification, Fragment research,
and private Telegram alerts remain part of the deployment. Existing limitations concerning
unverified identities, sale evidence, incomplete scans, and model validation still apply.

The source PostgreSQL database remains intact on Windows. Local workers were stopped before
the final backup. Their three Startup shortcuts were preserved under
`.local-runtime/vps-deploy/startup-backup/`; `deployment-handover.json` prevents the local
supervisors from accidentally starting a second collector or Telegram session.

## Deployment

- Host: `VPS1_HOST`, Ubuntu 24.04, 2 vCPU, approximately 2 GiB RAM, 80 GB disk.
- Release: `/opt/gift-radar/releases/20261015-vps1`, current symlink `/opt/gift-radar/current`.
- Dedicated unprivileged runtime user: `giftradar`.
- Native PostgreSQL 17.11 and Redis; no Docker. Existing Caddy is unchanged.
- Credentials: `/etc/gift-radar/runtime.env`, root:giftradar 0640; never stored in this report.
- Only DATABASE_URL and REDIS_URL differ from the original 46-key local environment.
- All application services bind to loopback. PostgreSQL uses local peer authentication.
- `gift-radar-collector.service`: API 8000, verified discovery, collectors and watcher.
- `gift-radar-learning.service`: API 8001, learning, sales research, Flip and TONAPI.
- `gift-radar-alerts.service`: private alert bot and API 8002.
- Systemd restarts failed processes; only one process per application service is started.

## Data transfer verification

The complete custom-format PostgreSQL archive uses zstd compression and no data exclusions.
Archive readability is checked with PostgreSQL 17 tools before transfer. Parallel encrypted
SSH transfer verifies the entire archive SHA-256 after assembly. Restore targets an empty
dedicated database, without `--clean`, reset, or deletion of the source database.

Frozen source: 2026-10-15 19:53:29 UTC. Exact row counts in all 39 public tables, migration
head `f1152026a0301`, and maximum snapshot observed_at/ingested_at are compared before the
VPS application starts. The two clocks are preserved; migration is not a new observation.
Source manifest: `.local-runtime/vps-deploy/source-manifest.json`.
Original database size: 11,911,706,291 bytes. Listing snapshots: 2,568,930.
Complete archive size: 1,122,699,269 bytes.

## Resource constraints

The 2 GiB server is a constrained configuration. It must be assessed with all application
services running; successful dependency installation alone is insufficient. Collection has
higher CPU/IO priority than training. Training uses one numerical-library thread, lower CPU
priority and a CPU quota; this can make cycles slower without removing their functionality.
Each service has a memory ceiling. An added 1.5 GiB swap file combines with the existing
0.5 GiB swap. Swap protects against transient memory pressure and is not equivalent to RAM.
PostgreSQL uses 128 MiB shared_buffers, 4 MiB work_mem and 50 connections.

The reusable visual image cache was transferred separately: 387 content-addressed images,
60,042,177 uncompressed bytes, each SHA-256 checked. The release's `.local-runtime` points
to `/var/lib/gift-radar/local-runtime`, which is writable by the service user inside the
systemd sandbox. Images are not copied into market snapshots. New Linux image resolution
and descriptor extraction have both been observed after this correction.

Do not interpret a short smoke test as proof of unlimited capacity. Monitor OOM events,
restarts, swap pressure, cycle durations and disk growth. No automatic history deletion is
configured. The original Windows database and archive are independent rollback copies.

## Operating the transferred application

Use the existing Telegram bot `/status` while the PC is off. A Windows monitor can read the
server without starting any local collector:

```powershell
powershell.exe -NoExit -ExecutionPolicy Bypass -File "C:\Users\nozi\Documents\giftproject\scripts\watch-vps.ps1"
```

The wrapper opens an authenticated SSH tunnel on local ports 8000-8002 and runs the existing
monitor. It closes only its own tunnel on exit. If those ports are occupied, it refuses to
start. The VPS services continue when the monitor or PC closes. No public API exposure is
required. The migration SSH private key remains ignored under `.local-runtime/vps-deploy`.

On the server, inspect (no credentials required in command text):

```sh
systemctl status gift-radar-collector gift-radar-learning gift-radar-alerts
free -m
df -h /
```

Do not restart old Windows collection after VPS ingestion begins: the two databases would
diverge and the Telegram session could be used concurrently. A rollback then requires a
fresh reverse backup with the VPS workers stopped, rather than resuming the frozen clone.

## Final verification

Verification receipt: `docs/evidence/vps-migration-2026-10-15.json`.

- Full restore: PASS. All 39 table counts match exactly before startup; both maximum
  snapshot clocks and migration head match. Invalid indexes/constraints: 0/0.
- All four sources have new VPS-originated observations persisted in PostgreSQL, and each
  has completed scans. Incomplete/page-cap semantics remain unchanged; Tonnel still rejects
  malformed provider records rather than accepting them silently.
- At 20:32 UTC: +12,840 snapshots since handover; frozen snapshots remain preserved.
  Growth is observations, not new sales. The controlled handover introduced approximately
  20 minutes without collection; no claim of gap-free history is made.
- Learning completed a full cycle, retaining 96 experimental model reports and zero validated
  models. The first cycle saved 3,831 forecasts and 200 evaluations (67 available,
  133 unavailable); subsequent cycles continued. No scope errors in the first cycle:
  96 EXPERIMENTAL, 36 INSUFFICIENT_HISTORY. Scheduled model fitting was not forced early.
- Sales watcher: new provider-value polls saved. Sales research: 14 new artifacts. Fragment:
  a new public observation saved; identity remains unverified and excluded from sale labels.
- Flip: 80 new decisions across four cycles by 20:32 UTC. TONAPI: 23 new verification
  records; shadow-only verification policy retained. Bot: ONLINE/private/paper.
- Visual enrichment: DESCRIPTIVE_FEATURES_AVAILABLE; two new image assets and descriptors
  saved on Linux by 20:32 UTC. Existing 387 cache files preserved.
- The small host exposed a 5-second timeout in Getgems late identity reconciliation.
  Read-only EXPLAIN measured 7.04 seconds, chiefly cold heap reads. Its bounded 200-candidate
  pass now permits 15 seconds per statement; the next live checkpoint was PARTIAL with an
  empty errors list. No identity rules, thresholds, or API budgets were changed.
- Monitor GET-only checks: all sections readable, complete=true. Sales status may take
  4-5 seconds; its monitor request timeout is now 8 seconds. The visible Windows Terminal
  window titled `Gift Radar - Live Monitor` is connected through the SSH tunnel.
- Autostart: all three application units, PostgreSQL and Redis enabled. Application APIs,
  PostgreSQL and Redis remain loopback-only. Exactly one collector process is running.
  A controlled collector restart loaded the timeout change; learning and bot were not restarted.
- Runtime measurement at 20:32 UTC: approximately 677 MiB RAM available, approximately
  412 MiB swap occupied; no OOM kills or automatic application restarts observed. Learning
  cgroup peak approximately 402 MiB. Root filesystem approximately 54 GiB free.
  This is a short live verification, not a guarantee about future retraining/data growth.
  All functions are enabled; the 2 GiB host can be slower than the PC on heavy research.
  The existing learning `worker_alive` field uses event age (180 seconds while waiting).
  A long active evaluation cycle can temporarily exceed that age before its next worker
  event, even while evaluations/forecasts are being saved. It is not proof of a dead process;
  inspect systemd state and new artifacts as well. This migration does not change that
  pre-existing liveness policy or represent the heuristic as continuous process telemetry.
- Checks after the timeout change: pytest 1,476 passed / 1 skipped; Ruff PASS;
  Mypy PASS (121 source files). PostgreSQL integration tests used only the isolated local
  `gift_radar_test` database. Windows monitor/guards parse under PowerShell 5.1.

No OS reboot, marketplace mutation, wallet action, threshold relaxation, source DB reset,
Docker operation, or duplicate collector was performed. Local Startup shortcuts are preserved
but disabled, and the local worker guard remains active. Keep the local database and full
archive until an independent server backup policy is established.
