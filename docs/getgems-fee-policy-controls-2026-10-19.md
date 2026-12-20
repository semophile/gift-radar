# Getgems fee, empirical policy and prospective controls — 2026-10-19

## Scope and safety
Read-only official Getgems endpoints, existing evidence worker and learning shadow worker. Product flag remains disabled; shadow research enabled. No second collector, marketplace mutation, wallet, transfer, database reset, migration or threshold relaxation. Existing workers were reloaded through their supervisors; autostart was not changed.

## Fee and offer contract
Live bounded probe: 17 GET requests, 29 TON offers from three collections. All 29 satisfy fullPrice = profitPrice + feePrice + royaltyPrice in integer nanos. Full price is buyer payment; profit price is current offer seller proceeds. Listing fullPrice minus marketplaceFee minus royaltyAmount is current listing seller net. These are not a promise of future exit proceeds, a realized profit, or a completed sale. Missing fields remain unknown. Non-TON is not converted.

14 offers onchain, 15 offchain; 11 restricted by attributes; one expired. Eligibility checks exact native collection/NFT identity, explicit asset domain, currency, remaining finite quantity, expiry, freshness and conjunctive trait restrictions. Correction selection precedes filtering. NFT offer endpoint: two onchain item requests returned 200 with empty items; two offchain requests returned 400. Existing offchain collection offers remain usable when their restrictions and domain match. Empty response is a scoped observation, not proof of global absence or a sale.

Successful offer-query evidence persists source scope and partial/completed response cursor separately from offer records, with active_count unknown where not independently established. Offers never become SOLD or confirmed execution labels. See `getgems-fee-offer-context-2026-10-19.md` and sanitized evidence JSON.

## Distribution-driven policy
Completed fixed 24-hour provider-cursor window across all 123 official registry collections. Latest saved bounded research: 1,338 observed provider SOLD events, all reader caps false, two policy proposals. Detailed distributions, exact native identities and quantitative rules are in `getgems-calibration-2026-10-19.md` and `evidence/getgems-calibration-complete-2026-10-19.json`.

The two data-ready groups are Chill Flames and Vice Creams. Proposed minimum hourly sales 3 and 2; minimum distinct comparable assets 3; positive-discount p75 guards approximately 3.438% and 2.905%. Quote-age p90 is diagnostic, clamped to existing freshness config. Existing structural activity minimum 2 was not loosened. Proposed guards are frozen in append-only calibration artifacts and referenced by subsequent shadow decisions; they require chronologically later validation. The fitting artifact does not use future outcomes and proves no trading edge.

Buyer diversity, observed volume, inter-sale distribution, inventory, trend and SOLD comparables are descriptive fields. Partial inventory is a lower bound. Absent/unknown inputs are explicit; provider cursor completion is not proof of full economic market coverage. Negative aggregate offer/ask spread is not executable arbitrage.

## Controls and outcomes
Every actual native WATCH/STRONG_WATCH must freeze a comparable unselected cohort immediately. Up to three nearest log-ask matches from the same native collection, currency, Model and Backdrop. All otherwise policy-eligible WATCH candidates are excluded, including candidates outside the bounded decision-output sample. Missing safe controls prevents WATCH; no fabricated control.

Frozen control evidence includes listing URL, native identity, observed/ingested clocks, metadata knowledge time, ask, matching version and non-selection reasons. Original decision and controls remain immutable. All decisions obey event/observed/ingested <= cutoff. Evidence and calibration provenance are preserved.

Existing shadow worker audits matched groups hourly, four decision groups per cycle, horizons 1h/6h/24h/3d/7d. Outcomes are content-versioned: late known provider SOLD appends a new revision instead of rewriting a prior censored outcome. No change is deduplicated. Unknown/censored coverage is never a negative sale label; cancellation/repricing are distinct. Matched outcome comparison is research, not realized PnL or causal proof of edge.

## Operational SQL fixes
Live measurement found a 5.03s timeout reading a whole day of offer revisions. Current offer/listing context now reads only the existing freshness interval; historical evidence is untouched. Current calibration endpoint reads its immutable artifact by checkpoint primary key, with a causal historical fallback for as-of. No timeout increase, new index or schema change.

GET read APIs: `/getgems/liquidity/status`, `/getgems/liquidity/calibration`, `/getgems/liquidity/controls` on the existing API.

## Verification
- Full suite: 1,635 passed, 1 skipped (Redis unavailable), two existing deprecation warnings.
- Subsequent final SQL/as-of/control PostgreSQL and service regression batch: 25 passed.
- Initial focused fee/offer/calibration/control batch: 95 passed.
- Ruff: PASS. Mypy: PASS, 129 source files.
- Tests use dedicated `gift_radar_liquidity_test`; production history is not truncated.

## Remaining limitations
Policy proposals have no later-window performance validation yet. Actual prospective control outcome count depends on real qualifying WATCHs, sufficient comparable unselected listings and future observed coverage. Provider SOLD and current offer prices are not confirmed execution receipts. Fees for a hypothetical future exit remain unknown. Product alerts were not cut over to the native shadow flow by this task.

## Final live verification
At 2026-10-19 12:43 UTC: API health OK; native flow SHADOW_RUNNING, EMPIRICAL_PROPOSALS_SHADOW, two calibrated collections, no newer health failure. Status read 0.217s, calibration 0.487s, controls 0.038s. Stored research registry 123/proposals2. Controls returns INSUFFICIENT_HISTORY honestly.

A bounded six-minute sample of 82 v2 decisions contained zero WATCH: 64 EMPIRICAL_POLICY_NOT_CALIBRATED, 10 STALE_OR_FUTURE_LISTING, 6 INSUFFICIENT_MODEL_BACKDROP_HISTORY, 2 STALE_QUOTE. This is a rotating partial decision sample, not the full market rejection distribution. Actual prospective controls remain zero because no real qualifying WATCH occurred; synthetic/PostgreSQL tests prove freezing and later outcome revisions, not actual live economic success.

Sanitized runtime and decision evidence: `evidence/getgems-fee-policy-controls-runtime-2026-10-19.json`, `evidence/getgems-fee-policy-controls-decisions-2026-10-19.json`. Most useful next action: accumulate chronologically later model/backdrop SOLD evidence and prospective outcomes; do not lower guards to force alerts.
