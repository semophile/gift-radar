# Getgems-first pivot — implementation and runtime report, 2026-10-19

GETGEMS_LIQUIDITY_PIVOT_PARTIAL: working native shadow; product cutover not performed.

EDGE_NOT_YET_TESTED

## What is implemented

Existing strict GET transport, shared limiter, evidence ledger/checkpoints and supervisors are reused. No second collector stack or new tables/migrations. Global fast page is followed by a fixed-window durable lane: cursor survives restart, a rejected page cannot advance completion, logical corrections remain immutable/deduplicated. Initial global interval is explicitly ten minutes (live audit needed three pages), not an invented seven-day completion claim. Sixty-second overlap remains a provisional boundary safeguard; measured late-event p95 is UNKNOWN.

Registry discovery persists native collection IDs; lazy metadata and rotating native current listings/collection offers use the same evidence worker/client. Metadata is after listing/offer work. Provider actors are domain-separated fingerprints of normalized, checksum-validated addresses, only for SOLD; raw owners do not enter persisted normal payloads. Old history is not rewritten to add actors.

Native projection separates provider SOLD, cancellation, transfer, LuckyBuy and bundles. It preserves currency; TON price/nano is verified at10^9, USDT conversion remains UNKNOWN. Robust quantiles/median/MAD and separate Model/Backdrop/Model×Backdrop cohorts use all knowledge clocks. Operational readers are capped at2,000 rows; this is observed partial flow, not complete seven-day liquidity.

Versioned native decisions reuse FlipArtifact. Explicitly calibrated policy is required; current empty policy yields SKIP / EMPIRICAL_POLICY_NOT_CALIBRATED. Native alert mode reuses existing outbox/dedup/cooldown, freezes snapshots and exact Getgems links, separates provider outcomes from execution/profit. Native mode filters legacy streams and queues. Conditional startup gates for legacy sources/ask-ML exist but ARE NOT ACTIVATED.

## Before / after measurements

| Metric | Before | After / limit |
|---|---|---|
| ENV / verified DB scopes |0 /9|native registry123 persisted; canonical optional|
| SOLD observed within7d sample |8,711 logical,8,711positive prices|live projection reads at most2,000rows, capped=true|
| Native currencies in baseline |TON8,708; USDT3|TON scale verified, USDT amount unit UNKNOWN|
| Canonically mapped baseline SOLD |849 /8,711|unmapped native sales remain usable|
| Event windows10m/1h/6h/24h/7d |8 /58 /328 /1,322 /7,689|baseline at original cutoff, not full-market totals|
| Original live closed10m |210events,9SOLD,3pages|later reconciliation9/9 in DB,0missing|
| Outside old9scopes, live10m |8/9 (88.89%)|registry discovery removes canonical requirement|
| Durable global watermark |none|2026-10-19T10:57:28.605000+00:00; declared recent interval only|
| Normal liquidity cycles |none|five sampled consecutive cycles,20decisions each,0WATCH|
| Cycle elapsed sample |not available|0.694–4.308seconds; n=5, not production SLO|
| Current collection offers |10sampled;3restricted; fee algebra10/10|rotating partial observations; expiry/quantity/restriction guards|
| NFT offer coverage |one400sample|UNKNOWN / not operationally integrated|
| Critical SQL2k SOLD |10k reader exceeded5s|warm n=3 p50 0.0552s,p95 0.0587s,max0.0591s|
| Other critical SQL |see evidence|warm n=3 each; p95 listings0.4634s,offers0.6475s,metadata0.001s,cancel0.0361s|
| Getgems requests/5min /429count |UNKNOWN|UNKNOWN; existing limiter/Retry-After retained, no target at hard cap|
| Full evidence totals/latency percentiles |bounded audit timed out|UNKNOWN; no timeout increase/index added|
| Mature native signals / edge |none|0; EDGE_NOT_YET_TESTED|

Measured query plans use existing source/kind/clock index. No new index or timeout escalation. Baseline logical SOLD corrections are deduplicated; raw observation counts are not economic sale counts.

## Runtime and checks

Only existing collection/API and learning processes were reloaded by their verified listening-port owners; their supervisors restart them. Alert bot was not switched or restarted into native product mode. PostgreSQL/backup tasks/autostart definitions unchanged. APP_MODE remains paper. Native shadow is opt-in via GETGEMS_LIQUIDITY_SHADOW_ENABLED=true; GETGEMS_LIQUIDITY_ENABLED remainsfalse. Old source collection, old Flip and learning are not claimed paused. Existing legacy evidence reports late_identity_resolution_unavailable separately.

HTTP health/status reader and monitor data read passed. A real immutable SKIP candidate was rendered locally with one exact Getgems button; marked TEST/NOT SENT. No fake WATCH or profitable alert was generated. Five sampled normal cycles and advancing durable watermark were observed, not72-hour stability.

Full pytest: **1,554passed,1skipped**,468.19seconds, two deprecation warnings. Initial full run exposed a stale hardcoded migration-head test; it now compares actual Alembic head. A separate run was stopped after production shadow .env flag could leak into test configuration. Final run explicitly disabled both product/shadow flags globally; individual shadow tests opt in. Isolated DB: gift_radar_liquidity_test on the same native cluster, never production truncation. Focused PostgreSQL31passed before full suite; full suite includes the new real JSON/immutability cycle regression.

Skipped / NOT RUN: test_repository.py::test_fastapi_lifespan_health_and_redis (Redis integration unavailable). No Docker or Redis repair attempted. Ruff app/tests/migrations PASS; Mypy app --follow-imports=silent PASS (125files); PowerShell5.1 syntax PASS. Final13focused tests passed after small serialization/privacy/enrichment ordering fixes.

## Explicit incomplete acceptance items

This is not a completed product cutover. Empirical production policy/calibration and qualified LIQUID_WATCH/HOT_FLOW generation remain unaccepted. Fee-aware decision context, candidate NFT offers, full inventory/competition trends, complete non-A comparable tiers, matched-control outcome aggregation and incremental discount-value experiment remain incomplete. Prospective native outcome hooks/control snapshots exist, but no mature selected cohort exists and control-vs-signal effectiveness has NOT been measured. No calibrated constants were invented and no validation thresholds weakened.

Global updates remain denied: two global pages found no registry-gift collection among100sampled items each; usefulness, NO_UPDATES and restart contract not established. This is lack of evidence of suitability, not proof no gift can ever appear. Seven-day feed completeness and exhaustive global-vs-collection reconciliation remain unproved; current watermark covers only declared recent interval.

Keep legacy sources active until replacement—including selection policy, real prospective outputs and normal live acceptance—is proven. Ask-proxy ML does not gate native shadow but remains in legacy product path. No historical data deleted/rewritten. No live execution capability added.

## Required final answers

1. Ordinary paid ReadApi provides usable priced provider SOLD: YES.
2. SOLD/cancelSale/transfer/listing: separate explicit event types.
3. Live TON price and nano10^9; storedUSDT unit UNKNOWN; no GRAM/GTON alias invented.
4. Baseline priced SOLD8,711/8,711 (100% positive provider-price sample); not100% independently verified.
5. Outside actual nine scopes:8/9 in fully paged live10m; longer interval UNKNOWN.
6. Single global page can skip an interval:210events required3pages; initial missing1later became0.
7. Updates remains denied; gift usefulness/restart/NO_UPDATES unproved.
8. Collection offers useful as provider buy-side observations; restricted/expired offers cannot become universal bids.
9. NFT offers availability UNKNOWN after400sample; not production integrated.
10. Validated actor fingerprints implemented for future SOLD, without raw normal-wallet exposure; historic diversity UNKNOWN.
11. Native collection liquidity does not require Telegram mapping.
12. Model×Backdrop computation exists causally; current metadata/sample coverage insufficient/unmeasured for complete market.
13. Sample current offer fee algebra verified; universally fee-aware selection not complete.
14. CORE/OPTIONAL/NOT_NEEDED/FORBIDDEN_WRITE matrix in audit document.
15. Legacy components actually PAUSED by this task: NONE; controlled cutover remains pending.
16. No historical production evidence deleted or rewritten.
17. Ask-ML is absent from new shadow path, still active in legacy product; not falsely marked paused.
18. Native branch is liquidity-first but live alert product not switched/calibrated.
19. Trading/write methods remain unavailable through Getgems transport; PAPER ONLY unchanged.
20. Next milestone: finish policy/context/control acceptance, then freeze30–50MATURE real prospective candidates and compare controls. No edge/profit claim now.

## Rollback

Set GETGEMS_LIQUIDITY_SHADOW_ENABLED=false and keep GETGEMS_LIQUIDITY_ENABLED=false; reload only existing managed collection/learning processes. Do not delete evidence, native artifacts, cursors, models or legacy history. No database restore/reset needed.
