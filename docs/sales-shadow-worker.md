# Automatic shadow sales research

The existing learning service on port 8001 runs an independent DB-only research task.
It starts only when both `learning_enabled` and `sales_research_enabled` are true.
It never creates collectors, marketplace clients or Telegram sessions. Ask learning
and trading thresholds are unchanged. A separate PostgreSQL advisory lock (719306011)
prevents simultaneous sales research cycles across learning service processes.

Every configured interval (default 3600 seconds), it selects verified collection
aliases and observed native TON/XTR scopes. Selection is bounded by
`sales_research_max_scopes` (default 12), rotated across intervals when coverage exceeds
capacity. Source inputs are read in a repeatable-read, read-only transaction with both
observation and ingestion clocks at or before the audit cutoff. Current projections
are not used as historical labels. Discrete/partial snapshots do not become negative
labels or continuous availability proofs.

The unchanged pure sales research engine audits 1h/6h/24h/72h/7d horizons and survival
evidence. CatBoost runs with one CPU only after its existing chronology, class support,
calibration and validation gates pass. An insufficient dataset stores an
`INSUFFICIENT_HISTORY` report rather than a probability. These are audit/validation
artifacts; no predictive model is deployed and no paper or real orders are created.

Migration d1122026a0901 adds only `sale_research_artifacts`. Reports are atomic,
append-only and unique per scope and interval bucket. Restart checks the same durable
bucket, resumes unfinished scopes and never replaces an existing report. Per-scope
read/research failures store a safe UNAVAILABLE reason without exception bodies and
do not prevent other scopes. A storage outage is retried by the independent task;
stale last-artifact time is the operational indication until storage recovers.

Artifact payload includes standard SaleResearchReport fields plus episode, outcome
and continuity counts, source observation age, partial-data and scope-capacity flags.
Oversized payloads store CAPACITY_EXCEEDED instead of a truncated model report.
Unknown comparable discount, source agreement or recent-sale-rate features remain
unknown; no fabricated feature is substituted.

Read endpoints should query artifacts with both clocks <= requested as-of, using
`scope=collection_id:currency` (or `worker` for cycle summary). Reading a status must
never trigger training. `status=SHADOW_VALIDATED` indicates the stored validation
experiment, not a deployed predictor or a probability of profit.

Verification: two unit tests (stable bucket/restart and advisory-lock exclusion),
three native PostgreSQL integration tests (actual insufficient dataset audit,
append-only history/idempotence, safe isolated failure, atomic insertion).
