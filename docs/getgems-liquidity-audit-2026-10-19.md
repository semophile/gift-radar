# Getgems liquidity Phase Zero audit — 2026-10-19

## Checkpoint

GETGEMS_LIQUIDITY_DATA_FEASIBLE, with partial audit limitations. Ordinary paid ReadApi returns usable provider SOLD prices and buy-side offers. This is provider evidence, never independent execution verification. Economic status: EDGE_NOT_YET_TESTED.

Original causal cutoff: `2026-10-19T10:26:22.079310+00:00`. 22 original authenticated GET calls plus four bounded metadata GET calls and four fixed-window coverage GET calls. Zero marketplace writes; production allowlist/runtime/configuration unchanged by this audit. Read-only SQL limit stayed 8 seconds; no indexes or timeout escalation.

Official schema: Getgems API 1.0.0, global ApiKeyAuth, `/public-api`. Official documentation: https://github.com/getgems-io/nft-contracts/blob/main/docs/read-api-en.md . Local inspected OpenAPI retained privately in `.local-runtime/getgems-liquidity-audit/openapi.json`. Sanitized measured evidence: `docs/evidence/getgems-liquidity-audit-2026-10-19.json`.

## Fixed-cutoff DB baseline

The successful original seven-day-observation sample contains **8,711 SOLD rows / 8,711 logical provider events**, all with positive finite price (100%). 8,708 currency TON; 3 USDT. Canonical mapped 849, unmapped 7,862 (90.25%). Provider-native NFT and collection IDs suffice for Getgems demand; cross-market mapping is optional enrichment. Event-time seven-day sales are fewer than observation-time sampled records; this is not a contradiction.

Environment scopes are **0**, durable verified DB scopes **9**, registry **123** (100+23, exhausted cursor). Runtime uses `verified_settings` to expand DB scopes. Original JSON outside count 8,711 compared ENV ONLY and is explicitly renamed; it is NOT a claim that all sales were outside nine runtime scopes. In the completely repaged fixed ten-minute live interval, **8/9 SOLD (88.89%)** are outside the nine verified DB scopes; top10 day collections contain0 verified scopes. Seven-day DB outside share remains UNKNOWN: bounded SQL remeasurement timed out.

Full evidence totals/distinct events by all kinds; cancelSale/putUpForSale/transfer/luckyBuy/bundleSale counts; all-history version/correction counts; known-collection share; event→observed and observed→ingested p50/p95/max remain UNKNOWN. The group aggregate and subsequent SOLD remeasurement each exceeded the 8-second bound under current production load. Original successful SOLD baseline is preserved. No unbounded scan or optimistic zero substituted.

| Event window | Provider SOLD | Volume, provider-native units | Unique NFTs | Active collections |
|---|---:|---|---:|---:|
| 10m | 8 | {'TON': '184.379999'} | 8 | 5 |
| 1h | 58 | {'TON': '1331.841554104'} | 56 | 34 |
| 6h | 328 | {'TON': '7153.866325690'} | 312 | 83 |
| 24h | 1322 | {'TON': '87607.105222928'} | 1225 | 113 |
| 7d | 7689 | {'TON': '396954.581787103', 'USDT': '2637'} | 6599 | 119 |

Volume above is sum of provider price by currency, not net proceeds or cross-currency aggregation. LuckyBuy and bundleSale are separate history types, not ordinary SOLD.

## Coverage / history completeness

Closed ten-minute global history required **three pages**, 210 distinct history events, **9 SOLD**, cursor exhausted. **1 SOLD** was absent in DB at the earlier cutoff; query happened afterward, so this can be normal ingestion lag or a gap, not proven permanent loss. One 100-row global history page cannot cover this measured 210-event interval; cursor exhaustion and durable closed-window checkpoints are required. Collection history was sampled once (10 items) but exhaustive per-collection comparison is NOT yet proved. The additional bounded top call returned10 entries, none inside the nine verified scopes; this is current top-day sample, not complete market coverage.

Restart-safe design: persist opaque cursor plus fixed minTime/maxTime and knowledge clock, append idempotent provider event identities/correction versions, overlap boundary windows, advance watermark only after exhaustion. This paragraph is a design proposal, not a deployed guarantee.

## Actual currency, fees and offers

History SOLD returned TON price `15.94` and priceNano `15940000000`, and further pairs `9.5/9500000000`, `5.379999/5379999000`, `24/24000000000`: exact factor 10^9. Schema documents price as TON and priceNano nano TON. USDT was observed in stored evidence only; its unit conversion is NOT assumed from the TON rule. No live GRAM/GTON alias was observed; no currency renaming or FX conversion is permitted.

Fixed listing example: fullPrice3850000000, marketplaceFee77000000, royaltyAmount0, currencyTON; schema describes FixPriceSale. This aligns to3.85TON gross and0.077TON fee using the established TON nano convention. These are this listing fields, not a universal fee constant. Collection stats live floor15.2 and floorPriceNano15200000000, totalVolumeSold183410.479456469 and totalVolumeSoldNano183410479456469 provide exact same-unit crosschecks. Stats carry no currency discriminator; retain provider stats attribution, do not combine with USDT or assume their multi-asset completeness.

Collection offers are real current buy-side demand: ten returned, zero expired at observation in this small sample, three attribute-restricted, all ten satisfy `fullPrice=profitPrice+feePrice+royaltyPrice`. Example100000000=98000000+2000000+0 currencyTON. ProfitPrice means after provider fees/royalties in schema; offer is not executed sale or a guaranteed fill. finishAt is timestamp, live13-digit values match milliseconds; quantity sample max1/purchased0. Repeated quantity change and whether expired offers may remain elsewhere are UNKNOWN. Never treat absence of expired in10 as endpoint guarantee. NFT offers for the sampled synthetic offchain native address returned400: candidate-level availability remains UNKNOWN; do not generalize all NFT offers unavailable.

Attribute metadata response contains `attributes`; basic-info includes image_url/name/slug/royalty_fees/floor/volume/sales_count etc. Presence is schema evidence, not proof of point-in-time historical NFT→Model×Backdrop coverage. Causal attribute cohort liquidity needs metadata observed/ingested clocks and sufficient retained history.

SOLD raw oldOwner/newOwner both valid address shape in five sanitized samples; raw wallet values were not retained in this report. Privacy design: validate/canonicalize address and persist stable domain-separated keyed fingerprints (`getgems:buyer:v1`, `getgems:seller:v1`); null/invalid staysUNKNOWN. This permits diversity analysis without real-world identity or profitability inference. Current safe sanitizer discards actor values, so historical diversity cannot be retroactively fabricated.

## Updates audit

Two bounded update pages200 NFTs total; first100 contained0 collections from the123-gift registry. Endpoint is global NFT `lastReindexAtCursor` stream and not gift-filtered. Sample does not prove gifts never appear, cursor restart/NO_UPDATES and listing/offchain event coverage UNKNOWN. No demonstrated replacement for gift history/catalogue rescans. Leave runtime denied. Audit-only transient STATIC_PARAMETERS exception was reverted in finally and not installed in runtime.

## Endpoint capability matrix

Every row below is GET, documented global ApiKeyAuth, one request per page. `after` is an opaque previous cursor; limit1..100. No rate tier is inferred from HTTP200. Proposed cadence is scheduling guidance, not a runtime change. Ordering is UNKNOWN except updates lastReindexAtCursor; never assume history chronological from description alone. JSON evidence stores exact parameters and response schema refs.

| Endpoint | Class | Live HTTP | Pagination | Purpose / proposed cadence |
|---|---|---|---|---|
| `/v1/server-status` | CORE | 200 | none documented | This method returns the operational status of Getgems. If the ok field is not true, there are issues with the site's performance: some functions may not work, or the API may return outdated data / active collection priority, 1-5min proposal |
| `/v1/gifts/collections` | CORE | 200,200 | after is opaque prior cursor; limit 1..100 | Get gift collections / cache by metadata version / daily |
| `/v1/gifts/collections/top` | OPTIONAL | 200 | after is opaque prior cursor; limit 1..100 | Get top gift collections / cache by metadata version / daily |
| `/v1/nfts/history/gifts` | CORE | 200,200,200 | after is opaque prior cursor; limit 1..100 | Get Telegram Gifts history / per completed history cursor; fixed closed windows |
| `/v1/collection/history/{collectionAddress}` | CORE | 200 | after is opaque prior cursor; limit 1..100 | Get Collection history / per completed history cursor; fixed closed windows |
| `/v1/nft/history/{nftAddress}` | OPTIONAL | 200 | after is opaque prior cursor; limit 1..100 | Get NFT history / per completed history cursor; fixed closed windows |
| `/v1/nfts/updates` | NOT_NEEDED | 200,200 | after is opaque prior cursor; limit 1..100 | Get NFTs sorted by lastReindexAtCursor for incremental synchronization / active collection priority, 1-5min proposal |
| `/v1/nfts/on-sale/{collectionAddress}` | CORE | 200 | after is opaque prior cursor; limit 1..100 | Get Collection NFTs on sale / active collection priority, 1-5min proposal |
| `/v1/nfts/offchain/on-sale/{collectionAddress}` | CORE | 200,200 | after is opaque prior cursor; limit 1..100 | Get Collection offchain NFTs on sale / active collection priority, 1-5min proposal |
| `/v1/nfts/offchain/on-sale/gifts` | CORE | 200 | after is opaque prior cursor; limit 1..100 | Get all offchain Telegram Gifts on sale / active collection priority, 1-5min proposal |
| `/v1/nfts/collection/{collectionAddress}` | OPTIONAL | 200 | after is opaque prior cursor; limit 1..100 | Get NFTs in specified collection / active collection priority, 1-5min proposal |
| `/v1/nft/{nftAddress}` | CORE | 200,200 | none documented | Get info about NFT by address. If there is no such NFT, you will receive error 404. / cache by metadata version / daily |
| `/v1/offers/collection/{collectionAddress}` | CORE | 200 | after is opaque prior cursor; limit 1..100 | Get offers for specified collection / active collection priority, 1-5min proposal |
| `/v1/offers/nft/{nftAddress}` | OPTIONAL | 400 | after is opaque prior cursor; limit 1..100 | Get offers for specified NFT / shortlisted candidates only |
| `/v1/collection/attributes/{collectionAddress}` | CORE | 200 | none documented | Get collection attributes / cache by metadata version / daily |
| `/v1/collection/basic-info/{collectionAddress}` | OPTIONAL | 200 | none documented | Get collection basic info data / cache by metadata version / daily |
| `/v1/collection/stats/{collectionAddress}` | CORE | 200 | none documented | Get collection stats / active collection priority, 1-5min proposal |
| `/v1/collection/stats-count/{collectionAddress}` | OPTIONAL | 200 | none documented | Get collection owners statistics / active collection priority, 1-5min proposal |
| `/v1/collection/top-owners/{collectionAddress}` | NOT_NEEDED | not probed | after is opaque prior cursor; limit 1..100 | Get collection owners top / active collection priority, 1-5min proposal |

CORE means useful semantically read-only candidate; current transport still controls actual allowlisting. top-owners intentionally not probed: unnecessary wallet dataset. Every create/cancel/accept/list/mint/transfer/reindex POST/write route is FORBIDDEN_WRITE even when tagged ReadApi.

## Required final answers — Phase Zero scope

1. Ordinary paid API usable SOLD+price: YES, nine live fixed-window SOLD and8,711 stored usable-price rows.
2. SOLD distinguished: explicit type sold vs cancelSale/transfer/putUpForSale; LuckyBuy/bundle remain separate.
3. Live TON price/nano scale10^9; stored USDT conversionUNKNOWN; offers/listings nano fields above.
4. Stored bounded sample8,711/8,711100%; live nine SOLD, five serialized sample pairs verified.
5. Outside old ENV scopes all8,711; outside actual nine verified scopes8/9 (88.89%) in the completely paged live10m window, longer DB windowUNKNOWN.
6. One page can miss events: 210 events requiredthree pages in10minutes.
7. Updates not proved useful; leave denied.
8. Collection offers useful: ten observed, includingthree attribute-restricted.
9. NFT offers one400; candidate availabilityUNKNOWN.
10. Buyer/seller fingerprint design feasible from live shape; current historical sanitizer lacks preserved actors.
11. Native collection/NFT liquidity needs no Telegram canonical mapping.
12. Causal Model×Backdrop liquidityPARTIAL: metadata exists; historical mapping completeness not proved.
13. Current offer net components coherent10/10; universal fees/all routes remainUNKNOWN.
14. Endpoint matrix above covers CORE/OPTIONAL/NOT_NEEDED; all writes forbidden.
15. This audit paused no runtime components; parent controlled-cutover report must record actual changes.
16. No historical evidence deleted or rewritten by audit.
17. Existing ask-proxy ML path unchanged by this audit.
18. Alert liquidity priority not changed by this audit; deployment result belongs in final implementation report.
19. This audit zero writes; paper-only policy unchanged.
20. Next milestone: immutable prospective liquidity-first cohort with observed offers/listings/price outcomes, fees and censoring, never claim edge from implementation.

Phase Zero limitations are explicit rather than a blocker to provider-native demand design. Final implementation verdict remains separate: GETGEMS_LIQUIDITY_PIVOT_PARTIAL until completeness, bounded baseline diagnostics, prospective engine and controlled-cutover acceptance are actually verified.
