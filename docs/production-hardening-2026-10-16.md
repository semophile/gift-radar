# Gift Radar: production read models and backup protection

## Changes

- Two necessary migrations: rebuildable `identity_heads` and a partial index for exact official Telegram listing URL / knowledge-clock evidence. Evidence, snapshots and labels remain append-only. The identity INSERT trigger updates heads atomically; a later head falls back to visible historical evidence for as-of reads. Source names are never used as identity.
- Exact identity and coverage aggregates use transaction-local 64 MB work memory. The ordinary OLTP defaults are preserved. No stale cache result is served after expiry; explicit as-of remains uncached.
- Telegram eligibility uses one indexed, causally visible official-listing existence probe per canonical gift. It preserves both observed_at and ingested_at, verified aliases and collection/slug checks. It does not require the latest quote to have a valid URL if an older visible official listing already supplied identity evidence.
- Watcher ownership now uses an AUTOCOMMIT session advisory lock with explicit unlock/invalidation, retaining single-instance exclusion without an open MVCC transaction across RPC waits. Its selection transaction has a 30-second statement bound and local work memory. RPC budget, priorities, trading thresholds, evidence policy and marketplace adapters are unchanged.
- Redis is optional and unused for collected persistent state. Windows has REDIS_ENABLED=false; `/health/redis` explicitly reports disabled / required=false / PostgreSQL persistence. It does not claim a Redis server is running. Enabled-but-unreachable Redis still returns 503.

## Verification

Full PostgreSQL suite: 1488 passed / 1 skipped / one existing Pyrogram deprecation warning. Ruff and Mypy passed. Final coverage-path integration check: 6 passed. Additional backup/readiness/digest tests after the full suite: 9 passed. Tests for late identity decisions, nullable subjects, original-history equivalence, immutable WAL, ownership exclusion and absence of a pinned transaction are included. The final full suite used a separate, temporary PostgreSQL cluster on port 54359 to avoid archiving test churn into production WAL.

Measured before: identity full-history EXPLAIN ANALYZE 31.87 seconds for about 2.6 million rows; coverage up to 12.71 seconds; Redis health 503. Projection with adequate local work memory: identity about 0.17 seconds, coverage 1.66 seconds. Official-identity coverage after the final indexed probe: 1.29 seconds; watcher queue with local memory: 0.91 seconds. Warm identity/coverage reads may be faster and retain their original as-of timestamp. These are measured samples, not latency guarantees. Large/deep historical queries may still hit their explicit safety deadlines.

## Backups

Daily logical dump at 03:00 local remains. A complete first logical dump plus visual cache and metadata have been SHA256-verified at the backup-only VPS destination `/var/lib/gift-radar-windows-backup`. No VPS collector/learning/bot is enabled; the second VPS/shop is untouched.

Project PostgreSQL archiving is on, with a 300-second archive timeout. `scripts/archive-wal.py` compresses each complete segment, checks duplicate contents and refuses to overwrite different bytes. Atomic local archive creation is tested. It never prints credentials. The archiver must return zero only after a successful archive.

Current-user backup tasks:
- Gift Radar Offsite Backup: bulk artifact copy every 10 minutes.
- Gift Radar WAL Backup: independent compressed WAL batches every 2 minutes; four bounded SSH/SFTP channels, full SHA256 and remote fsync before acknowledgement.
- Gift Radar Physical Backup: online full physical base backup weekly, Sunday at 04:00.

Pinned SSH host keys and the existing ignored SSH key are used. Paths are restricted to the explicit backup destination. Completed backups and WAL are not pruned automatically. Large transport pieces are checksummed/resumable; only temporary pieces of an already fully verified archive may be removed. Bulk copying does not block WAL scheduling. No marketplace request is involved.

The first physical backup is followed by manifest verification and an isolated recovery drill under `.local-runtime/recovery-check/` on port 54349, with archiving disabled on the clone. The drill must replay WAL to a post-backup LSN, compare counts when a preflight baseline is available, then stop the clone. The interrupted initial drill did not persist its preflight count: that baseline is explicitly unknown, not reconstructed as a fact. Its bounded target is after the backup End-LSN. It never replaces or stops the production data directory. A source-cluster logical dump cannot be used as a WAL-replay base.

The authoritative initial recovery/remote-chain state is `docs/evidence/backup-protection-2026-10-16.json`. It explicitly remains pending until the physical backup and required WAL segments have been verified remotely. A successful logical offsite copy alone is not a claim of verified offsite PITR. The scheduled chain checker updates that receipt after verified transfer cycles.

The scheduled uploader also runs `scripts/verify-offsite-chain.py` after success. It updates the chain receipt independently of Codex, requires exact physical-file hashes and a contiguous range of verified WAL receipts, and never treats a logical dump alone as PITR.

A separate source-only archive was scanned with Gitleaks (zero findings) and copied with remote SHA256 verification. Credentials, sessions and runtime files are excluded; operator credentials require separate secure recovery. Source archives must be refreshed after later code changes.

Local receipts: `.local-runtime/offsite-receipt.json`, `.local-runtime/offsite-wal-receipt.json`, physical `COMPLETE.json` and `RESTORE-VERIFIED.json`. The Windows user must remain logged in for the configured user-session tasks. Initial transfer and large archive uploads can increase offsite lag beyond the nominal 300-second plus 2-minute scheduling intervals; these are not a guaranteed RPO.

Remaining operational limits: no automated backup retention pruning or restore-drill directory cleanup is enabled. Monitor free disk space and retain a complete base plus its required WAL before any future cleanup. The recovery drill retains a cluster-sized local copy for review. Failure to transfer and eventual disk exhaustion must not be interpreted as healthy backups.

Official PostgreSQL contracts: [continuous archiving](https://www.postgresql.org/docs/17/continuous-archiving.html), [pg_basebackup](https://www.postgresql.org/docs/17/app-pgbasebackup.html), [pg_verifybackup](https://www.postgresql.org/docs/17/app-pgverifybackup.html).

## Coding-agent evals

Two private synthetic drafts and native semantic verifiers are in `.local-runtime/evals-from-sessions/`. Both starters fail; oracles pass five times; incomplete repairs fail; alternative correct repairs pass. Task-tree Gitleaks: zero findings. The copied source session stays local and ignored. Harbor/Docker oracle trials, image leak probe and a real-agent smoke were not run. These drafts are not an accepted Harbor benchmark or evidence of improved market forecasts.

## Recovery verifier repairs (17 October)

Windows requires separate pg_ctl output and server log files. pg_ctl can report started while a non-hot-standby recovery still rejects SQL; the verifier now waits for SQL readiness, retries only SQLSTATE 57P03, and preserves other failures. A durable preflight plan supports an explicit interrupted-recovery continuation. Manifest-verified streamed WAL in pg_wal is reused; later archived WAL is restored separately. Production is never the restore target.

Offsite digest caching: completed immutable archives retain their remotely verified SHA256 and local size/mtime fingerprint. Unchanged files avoid full rereads every two minutes; changed/legacy fingerprints are hashed again. This cache is not a periodic bit-rot scrub or protection against privileged timestamp-preserving tampering. Pending uploads are never recorded as verified. Cached metadata is saved before downstream transfers so a later network failure does not force a repeated multi-gigabyte scan.

## Verified local recovery result (17 October)

The isolated recovery reached post-backup target `3D/DA000000` (PostgreSQL replay log: `3D/DA000028`), promoted, and returned 3,520,851 listing snapshots with schema head `f1162026a0201`. Manifest and actual archived-WAL replay passed. Archiving was off on the clone, and the clone was stopped after verification. The first preflight source count was not persisted and remains null; no exact source-count equality is claimed. All 127 required WAL segments and the physical archive files already have remote SHA256 receipts; the tiny immutable recovery-proof file is sent on the next bulk pass. Consult the dynamic chain receipt for final offsite completion.

Scheduled SSH transport now supplies EOF explicitly for commands with no input; after that change the previously failing new daily visual archive transferred and verified. Heavy remote inventory/assembly/hash operations have separate bounded waits, while connection establishment remains 15 seconds. PowerShell 5.1 retains sanitized stderr, and every new upload cycle writes an explicit start marker.

## Final status: 17 October, 04:06 MSK

`LOCAL_RECOVERY_AND_OFFSITE_CHAIN_VERIFIED`: all physical files including the immutable restore proof, and all 127 required WAL segments, have remote checksum receipts. The new daily logical/visual/metadata backup also completed with Task Scheduler result 0. WAL uploads complete independently. The isolated recovery and test clusters are stopped; only production PostgreSQL 54339 and API/learning/bot 8000/8001/8002 remain. The visible Gift Radar monitor is open; final read-model monitor check: online=true, complete=true, unavailable=[]. No second collector was started. Application startup configuration and RPC budgets are unchanged.

Measured free space during final checks: approximately 85 GiB local and 24 GiB offsite. No backup/WAL retention deletion is enabled. The completed drill copy remains local. Weekly base backup creation is scheduled; repeat restore drills and safe retention/capacity management remain operational follow-up, not silently automated deletion. This verifies one concrete post-backup recovery point, not every future WAL record or a guaranteed recovery-time objective.
