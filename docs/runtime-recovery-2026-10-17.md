# Local DB interruption — 2026-10-17

Monitor reported total API unavailability after12:18MSK. API processes/listeners existed but project PostgreSQL54339 was absent. Unrelated Windows PostgreSQL service remained running; it was not modified. Project postmaster.pid referred to absent PID11344; pg_ctl status confirmed not running. After checking absent PID/listener and unchanged lock, preserved the stale lock outside PGDATA and started only the existing project cluster. No init/reset/restore, data deletion or second collector.

PostgreSQL replayed WAL and finished crash-recovery checkpoint; ready at13:31:41MSK. Collector-status and learning-status HTTP200. Four collectors resumed collecting with heartbeats6–9s and no error_code. Learning waiting. Original reason for the PostgreSQL process interruption is not established; stale lock was a recovery blocker, not proven crash cause. Disk free~66.5GiB.

Alert status remained STALE/ALERT_CYCLE_UNAVAILABLE after DB recovery; requested bot-only reload through its existing supervisor. Do not claim all alert functionality verified. Collector, learning and database were not restarted for that bot reload. Existing monitor automatically retries; no new monitor needed.

## Second interruption and durable runtime repair (~14:20MSK)

All application supervisors/APIs and the project PostgreSQL had exited; Windows had not rebooted. Who terminated the processes is not established. Created current-user Task Scheduler jobs for postgres/collection/learning/alerts, GUI-hosted without console flash, logon start + minute recovery, unlimited runtime, IgnoreNew and existing mutexes. No second collector. Application lifetime no longer depends on a Codex/terminal job. Existing Startup shortcuts and visible monitor preserved.

Collector supervisor stalled on the native PG launch path while the DB was ready. Separate PG supervisor now owns DB recovery; pg_ctl uses Process.WaitForExit for the control process only, not a native output pipeline/process-tree wait. Existing project cluster only, stale lock preserved only after absent PID/port verification. No initialize/reset/restore/schema change. PG recovered WAL and was ready14:22:24MSK. Collector API subsequently HTTP200: health0.03s/status1.19s, all four workers collecting, heartbeats~8s, no error_code. Existing learning/bot tasks running independently.

Full-start command: powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Users\nozi\Documents\giftproject\scripts\start-gift-radar.ps1". The earlier start-monitor command opens only the monitor. No full test suite run for this operations repair; live GET readiness used. Trading/thresholds/collector data policy untouched.
