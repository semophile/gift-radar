# Getgems narrow signal/control decoupling вЂ” 2026-10-19

## Audited old path
`app/getgems_flow/metrics.py:decide`: after collection liquidity, exact Model+Backdrop cohort was mandatory at ATTRIBUTE_LIQUIDITY; absence returned INSUFFICIENT_MODEL_BACKDROP_HISTORY. A separate distinct-asset gate followed. Old service path in `app/getgems_flow/service.py:cycle`: after decide returned LIQUID_WATCH/HOT_FLOW, freeze_controls was required together with listing_url; missing matches replaced the decision with SKIP / CONTROL_COHORT_UNAVAILABLE. Missing URL was a distinct safety requirement.

## New sequence
Native identity в†’ fresh current listing в†’ collection liquidity в†’ comparable ladder в†’ buy-side demand в†’ trend в†’ competition в†’ fee semantics в†’ concentration в†’ compatible calibrated economics в†’ signal decision в†’ independent control matching.

Controls are non-blocking. Valid WATCH/STRONG_WATCH with exact URL persists MATCHED or UNAVAILABLE and CONTROL_MATCHED/CONTROL_UNAVAILABLE independently. Evaluation, discount, reference and market eligibility do not change when controls disappear. Exact URL safety remains. No synthetic control, no synthetic live WATCH, no alert noise category added.

Existing shadow worker follows every qualifying signal, including UNAVAILABLE, for its own future outcomes. Such signals are excluded from matched-control pairs; unpaired outcomes remain explicit and UNKNOWN control coverage never becomes a negative label. Each cycle exposes signals_total, signals_with_controls, signals_without_controls and control_match_rate separately from eligibility. These are bounded-cycle counts, not all-time totals.

## Comparable hierarchy
A EXACT_COMBO (same Model+Backdrop); C MODEL_LEVEL; D BACKDROP_LEVEL; E COLLECTION_LEVEL. B is intentionally omitted: no defensible related-backdrop mechanism exists in this narrow flow. Select the first tier meeting the unchanged distinct-asset requirement, excluding the candidate itself and all future event/observed/ingested/metadata knowledge. Source/currency/collection remain exact. Collection liquidity does not require attribute history.

Frozen evidence includes tier, sample count, distinct assets, last comparable sale age, provider-price quantiles/median, MAD dispersion, bounded partial coverage, window, evidence IDs and fallback reason. Evidence-quality categories HIGH/MEDIUM/LOW/INSUFFICIENT express specificity, not a calibrated probability. Lower tiers never appear as exact combos. Provider SOLD remains distinct from independent executions.

## Calibration compatibility
No calibration artifact was refitted or rewritten for this task; guards remain unchanged. Audit of calibration.py establishes that existing v1 proposals were fitted using collection-level median provider SOLD, not exact-combo prices. Runtime validates immutable artifact version/clocks and freezes its actual declared window length as provenance.

Under collection-calibrated policy, BOTH the selected-tier discount AND the collection-reference discount must meet the same existing calibrated guard. This is a conservative conjunction, not an inferred tier-specific calibration or lower threshold. Legacy explicit EXACT_COMBO policy cannot be silently reused for fallback: incompatible cohort returns COHORT_CALIBRATION_INCOMPATIBLE. No new fitted percentages, liquidity/activity/freshness/fees requirements or reference-currency conversion.

## Immutability
New context version getgems-signal-controls-v3 and metrics version getgems-liquidity-v3-comparable-ladder distinguish new decisions and UUIDs from immutable v2 records. Control status freezes at original decision time. Future provider evidence appends content-versioned outcome revisions. Original decisions/calibration/evidence are never rewritten. Existing v2 follow-ups remain supported.

## Before-change audit and causal replay
Evidence: `evidence/getgems-signal-decoupling-before-2026-10-19.json`, cutoff 17:18:32 UTC. Bounded 20-minute sample, cap1000, 258 v2 decisions: 229 policy uncalibrated, 21 exact-combo history rejections, 6 policy-stale/future listings, 2 non-fixed-price. Zero WATCH. Fresh/liquid pass counts21 are sequential evaluated-policy gates, not claims that all other listings were stale.

Counterfactual takes at most12 unique old exact-rejected assets and reconstructs candidate/events/metadata, calibration and frozen market context at the ORIGINAL decision cutoff. It does not write signals or use later outcomes. Of12: A no usable evidence0; B valid Model4; C valid Backdrop0; D collection8; E pass all remaining gates0. Five still fail the unchanged calibrated collection discount; seven fail unknown competition. All12 progress beyond exact-combo rejection; that is not12 useful signals. Reconstruction had zero errors; bounded provider history truncation is recorded per replay row. This is an audit sample, not full historical market coverage or an unbiased policy performance estimate.

## Changed files
- app/getgems_flow/metrics.py вЂ” comparable ladder, quality/provenance, compatible dual-reference guard.
- app/getgems_flow/service.py вЂ” independent controls, v3, original empirical artifact provenance, bounded sequential funnel and experiment coverage.
- app/getgems_flow/controls.py вЂ” own unpaired outcomes and strictly matched comparison.
- tests/test_getgems_comparable_ladder.py вЂ” hierarchy/gates/cohort/future/stale/unknown tests.
- tests/test_getgems_flow_service.py вЂ” matched/unmatched equal eligibility, exact URL safety and v2/v3 identities.
- tests/test_getgems_controls.py, tests/test_getgems_controls_postgres.py вЂ” unavailable-control outcome separation/immutability.
- scripts/audit-getgems-signal-decoupling.py вЂ” DB-only bounded before/after and causal replay.

Collectors, provider ingestion, fee/offer semantics, .env, PG schema/config, autostart, product flag and old ask-proxy ML are unchanged. PAPER ONLY; no live trading/autobuy.

## Verification and final runtime
Relevant Getgems suite including dedicated PostgreSQL tests: 321 passed. Full pytest: 1,653 passed, 1 skipped (Redis unavailable), two existing deprecation warnings. Final post-change targeted PostgreSQL/service/ladder suite: 31 passed. Ruff PASS; Mypy PASS (129 source files). Tests use only dedicated gift_radar_liquidity_test; production history is not truncated.


After tests, only the existing API8000 and learning/shadow8001 workers were reloaded through their supervisors. No new worker was launched; PostgreSQL, unrelated bot and autostart untouched. API startup briefly refused connections while the supervisor replaced the existing process; normal health resumed.

### First normal v3 cycle, 17:22:06 UTC
| Sequential bounded stage | Count |
|---|---:|
| Current native candidates | 1056 |
| Fresh/valid under existing source freshness bound | 1053 |
| Explicit policy evaluated | 176 |
| Liquid collection | 176 |
| Tier A | 0 |
| Tier B (unsupported) | 0 |
| Tier C | 30 |
| Tier D | 3 |
| Tier E | 143 |
| Passed trend | 176 |
| Passed competition | 21 |
| Passed all economics | 0 |
| Eligible before output cap | 0 |
| Persisted WATCH | 0 |
| WATCH with controls | 0 |
| WATCH without controls | 0 |
| Control match rate | UNKNOWN (no signals) |

This full operational cycle is bounded/partial, not complete market coverage. Distinct denominators matter: source-fresh validity uses the existing global bound; policy freshness is subsequently checked only for calibrated candidates. The rotating20 persisted decision sample is separate: 19 uncalibrated, one collection-discount failure. No invented market WATCH was used.

Before/after persisted samples have unequal observation duration and rotating composition; do not interpret their counts as a performance uplift. The causal original-cutoff replay is the controlled diagnostic:12/12 gain usable fallback evidence,0/12 pass all other gates,5 economics failures,7 competition unknown. No controls were fabricated. Natural controls match rate remains unknown until a real signal exists.

Evidence: evidence/getgems-signal-decoupling-before-2026-10-19.json and evidence/getgems-signal-decoupling-after-2026-10-19.json.

Verdict: SIGNAL_CONTROL_DECOUPLING_READY. Natural WATCH count is an observed bounded-window count, not a claim of edge. Chronologically later signal outcomes and available matched-control comparisons remain required. PAPER ONLY; no live trading/autobuy.


Second normal v3 cycle verified at 17:23:30 UTC: SHADOW_RUNNING;892 sampled candidates,891source-fresh/valid,176policy-evaluated/liquid; tiers C30/D3/E143; trend176,competition21,economics0;WATCH0. API healthOK,status0.206s,controls0.030s,no newer health error. Runtime evidence: evidence/getgems-signal-decoupling-runtime-2026-10-19.json. This confirms repeated normal cycles, not only a manual invocation.
