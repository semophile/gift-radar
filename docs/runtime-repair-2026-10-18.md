# Gift Radar runtime repair вЂ” 18 October 2026


## Final live result — 19:11 MSK

All 10 probed GETs returned HTTP 200. Telegram, Portals, Tonnel and Getgems workers are alive with non-stale observations. The completed paper cycle at 19:06:40 MSK saved 20 decisions and 20 outcomes with 0 errors; 2 bounded same-snapshot SQL retries were recorded. Bot ONLINE, delivery failures 0. Learning is actively evaluating; last completed inventory remains Trained 148 / Validated 0. No validation/profit claim is inferred from activity.

Exact dataset read model: 4,717,050 observations, cutoff 18:55:40 MSK, not marked stale. This is a cached observation counter with its own as-of, not a current sales total. Runtime supervisor tasks postgres/collection/learning/alerts are Running. Isolated test PostgreSQL was stopped; production PostgreSQL was not restarted.

## Changes

- Tonnel HTTP-200 `invalid auth data` now reports `authentication_failed`, rather than `schema_changed`. Fresh authorization was saved directly to ignored `.env` from the local clipboard without printing it. Live allowlisted smoke returned 9 valid listings / 10 received; 1 premarket record was explicitly excluded. Existing collectors subsequently persisted fresh Tonnel data.
- Expensive display reads have a separate bounded read-only pool (5 connections, no overflow); ingestion retains its own pool. Status caches refresh ahead of expiry. Original calculation cutoffs/ages are retained; expired values are never returned as current. Getgems mapping counts share the existing aggregate. Strict absence/relisting metrics skip history only if no causally visible complete scans exist.
- Concurrent indexes cover Getgems evidence counters, watcher latest events, and pending forecast IDs/clocks. Watcher latest selection uses DISTINCT ON with deterministic ties and both clocks. Migrations: f1182026a0101 through f1182026a0401.
- Ordinary VACUUM completed on snapshots, evidence, learning artifacts and watcher events. No FULL vacuum, reset, restore, history deletion or PostgreSQL restart. Append-only tables now trigger normal autovacuum after 1000 + 0.5% inserted rows, instead of allowing a large invisible-to-index-only tail to accumulate. Some earlier bounded attempts expired; only subsequent completed maintenance is claimed.
- Analytics reads retain the exact complete bounded ID set. Point-in-time listing seeks, snapshot payloads and attribute lookups use batches of 128. Historical payload batches remain 512. No sampling, changed capacity limits, currency conversion, identity relaxation or clock relaxation.
- Pending learning reads resolve IDs before JSON and hash already-evaluated parent IDs once, excluding NULL parents. The lookup has a 15-second statement deadline. Mature evaluation now emits progress heartbeats, preserving completed-cycle trained/validated counts separately.
- Paper outcomes similarly resolve pending IDs before wide payloads, require decision ingestion by the cutoff, and retain censored/unknown ask-proxy semantics. One transient collection-context SQL timeout may retry inside a SAVEPOINT in the SAME repeatable-read snapshot; the 5-second statement budget stays unchanged. Retries are counted, unrecovered failures remain explicit, and no duplicate paper decision is created.

## Measurements

- Initial live probes: sales 503/~10s; Getgems 503/~10s; coverage 503/~6s; watcher queue ~8.5s and intermittent 503; identity intermittent/unavailable. Tonnel was stale for ~21 hours.
- After repair, all five read endpoints returned HTTP 200, cached response times ~0.02вЂ“0.06s. See the timestamped final evidence JSON for the latest probe, source freshness and paper cycle.
- Getgems full DB calculation improved from ~59s followed by failure to a complete ~11s read.
- Exact live pending-forecast read: 200 records in ~3.23s, within the original newly bounded 15s deadline.
- A previously failing paper context passed with unchanged 5s SQL limits. Both a small context (~0.2s DB work) and a failed-context reproduction with bounded payload reads passed.
- Snapshot visibility-map coverage after completed maintenance: 399233 / 400182 pages; learning artifacts: 205641 / 205647 pages. No observations were removed to achieve this.

## Verification

- Non-integration suite: 1291 passed. Focused PostgreSQL suites passed (final broad focused run: 46 tests); additional SQL-cancellation/savepoint and late-ingestion/NULL-parent regression tests passed.
- All PostgreSQL mutation tests ran only on verified isolated port 54359 / `.local-runtime/hardening/test-pg`; production uses 54339. The test cluster is stopped after testing.
- Ruff: `ruff check app tests migrations` PASS. Mypy: `mypy app --follow-imports=silent` PASS (122 files).
- Existing managed supervisors own replacement processes; no second collector was launched. PostgreSQL and collector/learning history were not reset. APP_MODE remains paper; no marketplace write/wallet/transfer operations.

## Runtime evidence and limits

`docs/evidence/runtime-repair-2026-10-18.json` contains sanitized current measurements. Check the cycle timestamp: an old completed cycle is never rewritten to zero errors while a new cycle is still running. Partial scans, page caps, unavailable sales receipts, and Validated: 0 remain honest data/research limitations. Dataset counters have their actual as-of timestamp and a bounded background refresh; they are observations, not sales. No trading edge or uninterrupted future uptime is promised.
