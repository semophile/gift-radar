# Quick runtime read-model repair — 2026-10-17

Confirmed alert failure with production DB in READ ONLY mode: outcomes read succeeded, refresh failed SQLSTATE57014 at the full-day decision JSON grouping (read_models.py). Replaced it with exact count(*) for all decisions (no JSON detoasting), and grouped only WATCH/STRONG_WATCH through the existing eligible partial-index predicate. Same day/ingestion cutoff and counts, no threshold, evidence, dedup or delivery changes. Read-only refresh then succeeded. Bot-only managed reload: /alerts/status returned HTTP200 ONLINE.

Dataset growth previously aggregated the entire wide snapshot history per interactive request. A trial lateral SQL aggregate still timed out and was REJECTED/reverted. The original exact dataset calculation is preserved; do not claim the raw full-count query became instant. Live global1h/24h endpoints now use bounded asynchronous exact read models (max2 keys, one job/key, retry backoff, refresh60s). Response retains the ACTUAL computation as_of/start and adds read_model_age_seconds/read_model_stale/refresh_in_progress; initial warm-up returns503, never zero. Explicit as_of/collection filters still use the original synchronous exact contract. Background bounded30s total /25s per SQL; global PG settings unchanged. No approximated count or signal input introduced; no schema/index/history writes.

Reloaded only existing collector API and alert bot through managed supervisors; database and learning process retained. Collector-status HTTP200, all sources collecting/not_due with recent heartbeat. No full test suite or production mutation tests run; bounded read-only diagnostics and live GETs only.

Background initialization needed a longer separate bound on this accumulated dataset:95s whole job/90s per statement and64MB transaction-local work_mem, at most two live hour keys. This is NOT an SQL query-speed claim or an increased interactive/global timeout; raw full-history count remains expensive. Errors now distinguish unavailable from warming. Existing exact dataset calculation was retained after rejecting the lateral experiment. Monitor source gains a Count as of/age label for subsequent launches. Alert refresh fix verified ONLINE on live GET.

Live completion: dataset-growth HTTP200 in0.026s, exact4129804 snapshots, actual cutoff2026-10-17T14:03:33.113845Z, read-model age70.66s. Initial computation completed successfully; no estimate/zero substitution. Bot ONLINE and core health200 confirmed. Full-history calculation remains heavy and runs only in bounded background refresh; no universal SQL-speedup claim.

## Stability follow-up
- Runtime tasks postgres/collection/learning/alerts are running; AC standby timeout is 0.
- Dataset live read model persists its exact cutoff/cache across API restarts, serializes refreshes, retries at most once per fifteen minutes and marks stale after thirty minutes. Exact original aggregation runs inside repeatable-read/read-only transactions with both time cutoffs. The experimental batched variant did not demonstrate adequate runtime and was removed. Background work is bounded to 300 seconds overall / 240 seconds per statement; interactive requests reuse the cached result. No production rows are modified.
- Alert failures now retain safe stage/type/SQLSTATE diagnostics; successful refresh clears these fields. A transient refresh DB timeout was observed under concurrent disk reads; read-only outcomes/refresh diagnostics passed and the bot returned ONLINE. Permanent absence of future timeouts is not established.
- Targeted Ruff and Mypy passed for the four changed Python files. Full suite was not rerun.

- Bot status now counts only suppression events instead of grouping every bot event; delivery/eligibility policies are unchanged.
