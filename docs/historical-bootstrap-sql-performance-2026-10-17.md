# Historical bootstrap: narrow SQL performance fix — 2026-10-17

## Outcome and scope

Historical SQL shape improved with existing indexes. No threshold, model feature, validation, identity, evidence, freshness, baseline, purge/fold, RPC budget or PAPER ONLY changes. Collector, watcher and marketplace adapter code is unchanged. One controlled learning API restart; supervisor, collector API, alert bot and PostgreSQL remained running. No application-autostart or .env edits, production DDL or database reset. A later explicit user request separately authorized removing flashing backup task windows; see below.

## Call path and cause

`learning.worker.cycle -> read_data -> repository.analytics_data(start=cutoff-2 days, compact_attributes=True)`; read-only REPEATABLE READ, statement_timeout=30000ms, work_mem=8MB, cap=200000. Successful base history was ALREADY reused across1h/6h/24h within each collection/currency; preserved. Failed/capacity-refused reads are not cached by the existing worker and may retry for another horizon; this unchanged limitation is visible in attempt telemetry. Target generation remains per horizon.

Two measured bottlenecks: (1) legacy OR/baseline-IN snapshot selection permitted a global snapshot sequential scan before collection restriction (estimated 2,832,858 post-filter rows); representative first statement cancelled after 30.029s. Full ANALYZE of the unsafe whole query was not forced: actual scanned rows/buffers are unknown. (2) historical attributes scanned the global time index, discarded 11,122,215 rows and read 249,308 blocks to return 58,965 rows. Measured execution 8.465s warm, previously 23.51s. Merely deleting ORDER BY still allowed a global 11M-row scan, so was rejected. A forced per-ID payload seek was also rejected after 18.8s random I/O.

## Fix

Restrict listings/collection first, use indexed per-listing LATERAL carry-in + changed-row UNION ALL. Both knowledge clocks remain bounded; carry-in uses both clocks<=start and latest observed/ingested ordering. Branches are disjoint. Remove unnecessary SQL sorting only from capacity probes; accepted quote order restored exactly in Python `(observed_at,id)`.

Use UUID-array/per-gift lateral attribute reads via existing `ix_gift_attributes_gift_id`, batches128. Preserve ALL historical transitions and kinds, not latest-at-end compression. Preflight exact selected-gift attributes before loading wide snapshots. Any overflow refuses the WHOLE dataset before filtering kinds; accepted datasets are never truncated. Snapshot payloads use batched512-ID existing primary-key bitmap reads, identical loaded columns, one transaction. No per-gift application roundtrips.

No new index/migration; existing `ix_listing_currency_latest`, gift PK and attribute gift index suffice. No timeout/memory changes. Experimenting with local16/32MB removed an observed5.2MB sort spill, but warm-cache confounding prevents causal speedup claims; final fix removes that unnecessary SQL sort instead. Final ID plans show zero temp blocks. Largest ID query:157965 rows,1.755s,211698 hit/11185 read blocks; snapshot history accessed by index-only seeks, no global snapshot SeqScan. A small SeqScan of listings (~97k rows) is bounded and distinct from scanning global snapshots.

Custom AND generic prepared plans tested for small/failing/largest collections: all use indexed snapshot seeks, equal returned counts18157/13775/157965, no spill. No global planner change.

## Fixed-cutoff production READ ONLY benchmark

Cutoff2026-10-17T01:58:12.885606Z, previous2days, TON. Each base dataset serves1h/6h/24h; this is not three independent SQL executions. Runtime is whole reader, maxSQL is one statement; no timeout evasion through setting changes. Concurrent production and tests cause disk contention; no OS cache flushing.

| Scope | Before | After | Max SQL after | Quotes / attributes |
|---|---|---|---|---|
| small `5933531623327795414` | 10.874s / success | 11.212s / success | 1.399s | 18157 / 71991 |
| medium `6042113507581755979` | 30.027s / DBAPIError | 30.450s / success | 1.848s | 18366 / 94815 |
| failing `5832279504491381684` | 30.019s / DBAPIError | 22.594s / success | 4.867s | 13775 / 58965 |
| largest `5999298447486747746` | 31.368s / DBAPIError | 59.552s / AnalyticsCapacityError | 16.910s | refused / >200000 |

Small-case overhead increased slightly; no universal speedup claimed. Medium total30.45s succeeds because no individual SQL exceeds1.85s. Largest59.55s is an intentional unchanged capacity refusal after200001 attributes, not timeout and not successful training. It avoids loading quote payload after refusal. Other cases have zero57014 in these bounded reproductions. Full result equality cannot be asserted where legacy timed out.

## Dataset equivalence and causality

Small representative production Dataset SHA256 matches legacy exactly: `1b4ee4bcb2e3cea4d411bedd9376d346f0b78efcd76a5e35439c7b0311dbd5fc`. Includes identities, currencies/prices, clocks, attributes, scans, mappings and order.

PG regression compares legacy ID selection plus original noncompact attribute branch against optimized full Dataset; deterministic79h dataset compares frames and target examples at1h/6h/24h. Tests cover observed/ingested boundary, late mapping, late conflict and prior-attribute carry-in, empty/unavailable data, tombstones, currency exclusion, both capacity branches,257-gift batch boundaries, timeout as technical error, and safe reuse across horizons. No current identity-head substitution: mapping proof/created_at known-at behavior preserved. Missing data never becomes a negative sales label.

## Common failure-mode audit A–M

- A: global snapshot scanning proven; replaced by scope-first indexed seeks.
- B/E: no identity-history join in this reader; existing mapping proof/known_at retained; current identity heads cannot substitute historical proofs.
- C: historical attribute branch was ordered global history (not DISTINCT ON); current point reader has DISTINCT and is outside this narrow fix.
- D/K: unnecessary ID/payload SQL sorts removed; measured spill, final no temp blocks; memory remains8MB.
- F: already one base history per pair, no duplicate horizon reads; tested.
- G: existing frozen recorded examples already preferred when >=20; retained. Latest projections cannot replace historical transitions causally.
- H: bounded max+1 capacity probes, early attribute refusal, bounded SQL payload batches; full accepted Dataset still materialized by existing contract.
- I: no application per-gift query loop; set-based lateral SQL plus bounded batches.
- J: custom/generic plans measured, indexed in both.
- L: existing composite snapshot and gift-attribute indexes reused, no redundant index.
- M: no new JSON parsing/feature extraction; raw attribute transitions retained because latest canonical state would leak or erase history.

## Legacy failing scopes

Sanitized JSON records 72 bootstrap failures across18 collection/currency pairs (56 failure records have a later trained pair;60 cutoffs recoverable) from recent completed cycles with collection/currency, inferred horizon and cutoff when recoverable. Legacy worker did not emit duration/rowcount/cutoff for every failure; unknowns stay null. Horizon inference is explicitly last matching training event in cycle. All18 formerly failing pairs additionally have exact underlying snapshot counts at the fixed reproduction cutoff in JSON, explicitly separated from each legacy event cutoff. Benchmark provides exact cutoff, counts and measured durations for representative cases, not fabricated per-legacy-event values. Failure was not strictly monotonic in size: cache/IO and plan shape matter; a small successful reader was slightly slower after batching. New bounded worker telemetry emits attempts/completed/timed_out/errored/capacity_refused, per-scope cutoff/window/rowcounts and p50/p95/max, without exception bodies. Metrics cover SQL-reader duration, excluding target CPU; capacity refusal is separate from technical failure.

## Normal learning cycles after loading fix

- Completed 2026-10-17T03:21:35.536755+00:00: 3304.2s; Trained=133, Validated=0; bootstrap={"attempts": 24, "completed": 24, "timed_out": 0, "errored": 0, "capacity_refused": 0, "records_omitted": 0, "duration_population": "recorded_sql_reader_attempts", "p50_seconds": 3.935626, "p95_seconds": 15.563187, "max_seconds": 17.538323}

Restart evidence:05:26MSK, old interpreter14716 ->15380, one listener; collector15080, bot6408, PG11344 unchanged. New worker acquired learning advisory lock719306010; no duplicate collector/worker introduced. The unchanged implementation-digest rule invalidates cached old-code reports and triggers ordinary retraining after loading the fix; no manual retrain or promotion was forced. Worker executes existing settle(up to200 forecasts) before first training event; this is not historical_bootstrap. No settle/policy change to manufacture completion.

## Checks

- Focused PostgreSQL/learning suite:40 passed in128.37s.
- Full pytest: 1504 passed, 1 skipped, 1 warning in 705.23s (0:11:45).
- Ruff `app tests migrations`:PASS.
- Mypy `app --follow-imports=silent`:PASS,121 source files.
- Mutating tests exclusively isolated PG54359, verified data_directory; production54339 only READ ONLY diagnostics plus ordinary existing worker writes.
- Semantic-file SHA comparison with pre-task source archive:all unchanged (features/models/training/integrity/prediction, scheduler/config, watcher worker and marketplace adapters).

## Separately authorized backup-window correction

During cycle observation the user reported periodic flashing PowerShell windows. Four owned interactive backup tasks directly launched powershell.exe with -WindowStyle Hidden; WAL repeats2min/offsite10min, which can allocate a console before PowerShell hides it. Updated only these Actions to GUI-hosted wscript.exe //B //Nologo and a fixed-mode allowlisted launcher. Triggers, Settings, Principals, RegistrationInfo XML verified identical; original task XML saved privately. Collector/learning/bot/visible-monitor startup unaffected. Backup algorithms unchanged; future backup installer uses the same launcher. PowerShell5.1 parse PASS; actual benign launcher probe confirmed console_visible=false under5.1.22621.6931 and preserved child exit37, so backup failures are not silently converted to success. No collector or learning restart for this correction.

## Limitations

Do not treat Trained as cumulative intelligence. Large histories still correctly refuse above200000 attributes; no policy relaxation. Total cycle latency also includes point reads/settlement, CPU training and other workloads, outside this historical SQL fix. One warm successful run is not proof of permanent stability. Unknown legacy EXPLAIN actuals and insufficient runtime observation must remain explicit.
