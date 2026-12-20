# Getgems-first provider liquidity — staged architecture

Status: implementation staged, PAPER ONLY; engineering success does not imply economic edge. See `getgems-liquidity-audit-2026-10-19.md` for live provider evidence and units. Product cutover is not accepted by this document.

## Boundaries and causal truth

Existing strict `app/adapters/getgems_read.py` transport remains the only outbound read path: fixed host, explicit method/path/query allowlists, shared limiter and Retry-After, no wallet/write API. Ordinary paid ReadApi is enough for sampled SOLD and collection offers. The ReadApi tag does not authorize POST writes. Updates remains denied in production.

Existing append-only MarketplaceEvidence remains raw provider fact storage. `history_fact` sanitizes raw owners, keeps stable native provider event identity and pseudonymous provider counterparty keys. Fingerprints normalize raw/friendly addresses to workchain/account form then hash a Getgems-specific domain; they are pseudonyms, not independent execution proof or real identities. Seller/buyer roles remain separate payload fields; same wallet may have same pseudonym across roles for concentration research. No raw wallets in normal outputs.

Provider event key includes native NFT, provider transaction references and type, or weak time fallback. Repeated observations keep same record key; provider corrections, including actor corrections, append a changed record version under same logical event. Projection chooses latest correction known by cutoff, never overwrites prior facts. When evaluating T, event_at, observed_at and ingested_at must all be <=T; late backfill is not historic knowledge. Missing actor remains UNKNOWN. Hash-address validation is shape-level; independent wallet authenticity is not claimed.

`app/getgems_flow/metrics.py` is pure provider-native projection: collectionAddress+nftAddress, optional canonical enrichment. Separate per-currency windows10m/1h/6h/24h/7d, native SOLD counts, distinct assets, robust quantiles/MAD, known actor concentration, time gaps and causal model/backdrop cohorts. Never sum currencies. Only the verified TON nano contract decodes price; unsupported currencies preserve native code and UNKNOWN unit. cancelSale, transfer, disappearance, LuckyBuy and bundleSale do not become ordinary fixed-price SOLD. Offer observations are buy-side demand, never fills.

`app/getgems_flow/service.py` reuses evidence, existing immutable FlipArtifact storage and checkpoints. Quote candidates require exact native identity, observed/ingested chronology, fresh fixed-price state and exact persisted/verified listing URL; later known SOLD/cancelSale invalidate old asks. Metadata must match exact native asset+collection and be known by cutoff. Historical sale metadata joined today cannot become a feature known yesterday. Controls freeze contemporaneous same-cohort asks separately from sale outcome labels.

## Bounded work

Current staged service uses5s SQL statement timeout. Default fact cap10,000, metadata cap2,000, listing_quote cap2,000 and cancel history cap2,000; reads request cap+1 and surface truncation. Bounded enrichment inspects recent200SOLD and500metadata records before shortlist lookup. Partial/capped windows must never claim complete market or absent-sales certainty. Registry/enrichment checkpoint state is independent of history catch-up. Existing history paging checkpoints and shared source lock prevent duplicate collectors; single native liquidity worker uses advisory lock719319001.

These are bounded CPU/SQL/request budgets, not evidence that all production cycle timings passed. Per-cycle artifacts/checkpoints describe observed cap/coverage and errors. API GET read models use existing persisted artifacts; no outbound provider calls or market mutation by reading dashboard/alert buttons.

## Gating and activation

`GETGEMS_LIQUIDITY_ENABLED` defaultsfalse. Product flag remainsfalse until controlled cutover acceptance. A separate `GETGEMS_LIQUIDITY_SHADOW_ENABLED` defaultfalse is being introduced for prospective normal-cycle observation without replacing current collectors/alerts. Check actual code and runtime report before claiming shadow enabled.

Policy defaults to empty/unconfigured. DecisionPolicy requires explicit calibration_id, minimum hourly sales, comparable count, discount and freshness; passing constructor guards does not make these empirically calibrated. No made-up low liquidity thresholds just to obtain alerts. Current unknown offer demand/competition/fees/concentration gates must fail closed. Actual live collection offers show fee algebra10/10 but this single sample does not verify fee schedules for all assets or candidate offer eligibility. Unknown fees are notzero and profit is not guaranteed.

Existing Telegram alert native branch verifies getgems-liquidity-v1 immutable snapshot, native asset/collection, fresh causal clocks, positive price/currency, liquidity decision and exact source link. Bot must not send actionable messages before source gates/calibrated policy pass. Delivery/missed messages are not trading returns.

Old source collectors, ask-proxy ML, execution research and old alert branch must not be paused merely because replacement imports/tests succeed. Shadow mode is measurement only. Full cutover requires normal live cycles, bounded runtime/error checks, measurable history capture and immutable prospective evaluation. Rollback returns product flagfalse while preserving new evidence/artifacts and existing source collection; never delete history or loosen verification.

## Economic acceptance

EDGE_NOT_YET_TESTED. Need prospective cohort counts, liquidity rejection funnel, time-to-provider-SOLD with right censoring, baseline controls, offer and fee coverage, risk/concentration diagnostics and realistic observed fill evidence. Provider SOLD can support Getgems liquidity without pretending independently verified execution. Staged architecture is not an ML improvement, profit proof or completed full product pivot.
