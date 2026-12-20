# Backup, retention and disk protection РІР‚вЂќ 2026-10-20

## Incident and repaired causes
Windows C: filled completely. Native PostgreSQL could not create WAL and repeatedly failed recovery. Primary recovered after removal of the explicitly approved stopped recovery-test clone. Application workers were recovered before this maintenance task. No production history/database reset, Docker operation, marketplace write or collector duplicate.

The existing pinned backup VPS was also 100% full. A transport retry left a 5,264,032,618-byte duplicate `base.tar.zst.partial` beside the already verified immutable final archive. Both hashes were checked live before removing only the duplicate. The old uploader stored numbered parts AND assembled full copies, needing approximately twice the file size. This transport has been replaced by resumable SHA256-checked chunks written to one partial file, followed by full-file checksum verification, fsync and promotion. Old transport pieces are discarded only while their immutable completed local source is retained. Remote/backup operations stay inside the pre-existing backup directory on the pinned host; other VPS applications are untouched.

Found/fixed the physical task launcher path `scripts/scripts/backup-physical.py`. Fresh online physical backup was started successfully after that fix. Rate bound50M; low local headroom prevents starting another large backup. Logical backup has a20GiB guard, physical40GiB guard; isolated recovery needs manifest bytes + streamed WAL bytes +12GiB reserve. No primary PostgreSQL restart or collector stop for these changes.

## Installed schedule
All tasks run as the existing user through hidden wscript/PowerShell; no flashing console, no administrator requirement and no application autostart change.

- Gift Radar Disk Health: every 2 minutes, independent of slow backup/recovery/upload locks.
- Gift Radar Maintenance Backup: every 5 minutes. Retention/recovery work acquires the shared uploader lock and its own single-instance lock.
- Gift Radar WAL Backup: every 2 minutes, same uploader lock.
- Gift Radar Offsite Backup: every 10 minutes, same uploader lock.
- Gift Radar Physical Backup: daily 04:00 local Windows time, online backup then isolated recovery test and successful-clone cleanup.
- Existing Native Daily Backup remains installed.

A task status Ready while an already running manual backup owns its mutex is expected. Duplicate invocations exit without creating extra producers. The recovery fallback in maintenance picks up COMPLETE physical backups missing their recovery proof after a restart. Current large operations continue asynchronously; completion requires actual receipts, never a timer.

## Retention contract
1. Keep three complete local logical sets, one latest complete verified offsite logical set and two newer restored/offsite-verified physical bases. Original completion and recovery evidence stays auditable; retired physical bases get separate RETIRED markers. Retirement records prevent an uploader from recreating intentionally retired copies.
2. Do not retire a physical backup unless TWO newer physical bases have manifest/WAL-replay proofs and their required immutable files are verified live on the remote host. No production source directory is eligible.
3. Prefer a64GiB local free-space target. Keep at least24hours of local archive cache. Only old immutable cached WAL whose local fingerprint/hash AND fresh remote SHA256 match may be evicted, and only with a validated restored offsite base. Initial bounded cleanup verified4,406 WAL files and evicted34,355,827,326 bytes (about32GiB) from LOCAL CACHE only. Offsite copies were retained. Primary pg_wal is never a cache-pruning target.
4. Obsolete-WAL chain pruning requires a recent (<=36h), successfully restored base with a freshly verified offsite copy. Preserve continuous WAL from that newest base and the Start-LSNРІвЂ вЂ™tested target-LSN intervals of all non-retired older recovery points. Different timelines, history files and ambiguous names are preserved. If the fresh base/proof/upload is missing, this pruning does not run. Old completion evidence is not edited to claim a new recovery.
5. Capacity thresholds are guards, not permission to discard unverified files. On missing proof, hash mismatch, unsafe path, SSH failure or insufficient reserve: no eligibility bypass and BLOCKED/NEW_BASE_REQUIRED status. Collection keeps running.

Old remote logical sets16/17 October were retired only after verifying the newer full remote18 October set AND their preserved local originals. Removed3,645,706,248 remote bytes. These were redundant BACKUP SETS, never source history. Newer queued copies replace them normally. The initial local-WAL cache cleanup and remote logical retirement were applied; the new-base obsolete-chain pruning remains gated by the in-progress new base's actual recovery/upload proofs.

## Recovery after cache eviction
`scripts/restore-wal-check.py` can fetch an evicted WAL from the pinned existing offsite host using the verified receipt hash. It writes only beneath `.local-runtime/recovery-check/`, never production pg_wal. Live read of an evicted9,121,519-byte compressed WAL verified SHA256 and decompressed to16,777,216bytes; no DB mutation. Wrong hash/path/name fails closed.

For a manual recovery drill use the wrapper/physical job ownership; the isolated port is54349 with archive_mode=off. Successful temporary clone is deleted after proof is persisted and its postmaster stops. Failed/unverified material is not mistaken for a usable backup. No full restored clone remains simply because a test succeeded.

## Local visibility
- `.local-runtime/disk-backup-status.json`: current disk status and most recent retention/offsite result.
- `.local-runtime/disk-backup-history.jsonl`: small status records over time, not private DB payloads.
- `.local-runtime/wal-retention-proofs/`: names/hashes/proof for future applied cache evictions.
- `.local-runtime/offsite-receipt.json`, `offsite-wal-receipt.json`: verified transfer and retirement receipts.
- `watch.ps1`: disk free space directly from Windows even when API is down, backup status and age. Warning below40GiB, critical below10GiB. UNKNOWN/BLOCKED/NEW_BASE_REQUIRED is not green. No new Telegram messages or marketplace writes.

Useful commands (do not launch a second collector):

```powershell
Start-ScheduledTask -TaskName 'Gift Radar Maintenance Backup'
Start-ScheduledTask -TaskName 'Gift Radar Offsite Backup'
Get-Content .local-runtime/disk-backup-status.json
```

## Verification
Full pytest: 1670 passed, 1 skipped(Redis unavailable), two existing deprecation warnings. Final focused backup/retention/restore safety tests: 28 passed, including insufficient/missing remote proof, corrupted WAL, wrong production destination, protected timelines/tested ranges, and refusal to retire a third base before newer offsite copies exist. Ruff PASS; Mypy PASS, 130 source files. PowerShell 5.1 parser PASS; the maintenance scheduled task ran successfully (exit0). The visible monitor was reloaded; collectors were not restarted for this maintenance task.

## Current limits / truth
The new physical base `20261020T044716Z` is created (COMPLETE receipt). The isolated recovery check is still running. The logical 19 October offsite upload completed and passed its checksum checks. Neither the new full recovery nor its offsite copy is reported PASS before completion. Existing older recovered base/offsite hashes were verified. New-base retention cannot advance until the new real recovery+offsite receipts exist. Snapshot history in the production DB was not deleted or rewritten.

This protects disk through verified retention; it cannot guarantee unlimited storage for an append-only database or a backup host with unrelated workloads. Low space, stale/new-base-required or network failure remains visible and never licenses deletion of the only known copy.


### Capacity repair and bootstrap priority
On the backup VPS, ext4's 5% reserved block setting was saved to `.local-runtime/offsite-filesystem-reserve-before.json` and reduced to1%. This exposes3,435,823,104 additional bytes without resizing the filesystem or deleting data. Rollback on that SAME filesystem: `tune2fs -r 1048531 /dev/vda2`. The source/local filesystem was not tuned.

Two stale deployment artifacts and81 transport chunks under `/opt/gift-radar/staging/` were SHA256-matched against preserved Windows originals before removal:2,698,907,658bytes. Installed venv and PostgreSQL data were untouched. Stale WAL-transfer partials may be discarded only under the uploader mutex after15minutes and with a CRC-valid retained local gzip plus matching compressed prefix hash and unchanged remote file metadata. Completed backups are not transport partials.

WAL uploads now reserve priority for a newer physical base/recovery proof until its five required files have reached offsite; otherwise incremental writes could consume the exact space needed to advance the base and safely retire obsolete WAL. Temporary OFFSITE_PHYSICAL_PRIORITY is queueing, not evidence of a completed copy or a collector failure.

Visual retention also requires every retired logical set's visual hashes to be contained in keeper sets. Unique or unknown historical images preserve the older backup. The already-retired16/17October image sets were checked against the18October keeper:1104/1564assets fully covered.

The base backup at20261020T044716Z has completed: base.tar.zst7,237,977,947bytes; streamed pg_wal.tar.gz1,289,466,723bytes. Its isolated restore check is in progress. The19October logical offsite set completed at2026-10-20T05:08:46UTC. Current collection stayed fresh for all four sources throughout the observed maintenance checks.

A standalone physical base and extra PITR-WAL to the exact later test target are separate statuses. The verifier now exposes OFFSITE_BASE_VERIFIED_PITR_WAL_PENDING rather than calling missing PITR WAL a missing physical file. Obsolete-WAL pruning preserves all WAL from the newest base start; it does not declare the later offsite PITR target verified before those records arrive. Default `pg_verifybackup` checks required streamed WAL before the local replay drill, per [PostgreSQL17 documentation](https://www.postgresql.org/docs/17/app-pgverifybackup.html); the later real restore remains required and is not replaced by checksums.


### Final deployment notes
Disk health now has its own hidden2-minute task; a long restore cannot suppress local space checks. The monitor shows CREATING / VERIFYING / OFFSITE_PENDING / BASE_COPIED separately from retention status. Temporary clone allocation can lower free space during the drill; successful clone cleanup is automatic. The full final test log is `.local-runtime/backup-safety-final-pytest.txt`; additional final backup safety tests passed28cases after the later transport/priority refinements.

The uploader has at most two chunks in flight. Capacity failure stops within that window instead of enqueueing the rest of a multi-GB archive. Each new chunk checks the remaining remote reserve; partial progress is resumable. Physical uploads wait for a real local recovery proof. WAL upload scope excludes WAL superseded by the fully copied new base while preserving older tested points, so old incremental backlog cannot consume the space reserved for the new base.

Active WAL receipts remain bounded to retained files. Retirement details append to `.local-runtime/offsite-retired-wal.jsonl` instead of rewriting an ever-growing retired-file map. Logical/physical completion and retirement metadata remain separate from production observations.
