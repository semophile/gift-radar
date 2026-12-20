# Getgems fee and offer context — 2026-10-19

## Result

Bounded ordinary ReadApi inspection: **17 GET requests**, paced at 2 seconds with the existing `ReadApi` shared limiter/client. No write methods, environment edits, database writes, runtime changes or product activation. The request cap was 25. Credentials were read through `Settings`; no authorization, error body, owner/wallet address or private response was persisted.

Evidence: `docs/evidence/getgems-fee-offer-context-2026-10-19.json`. Reproducible bounded probe: `scripts/probe-getgems-fees.py`. The JSON includes sanitized numeric fixtures, native identity hashes, response shapes, endpoint/status records, observation time, official cached schema excerpt and schema SHA-256.

## Contract and arithmetic

The official cached Getgems OpenAPI was inspected, including `Offer`, `OfferWithStatus`, `FixPriceSale`, `CollectionOfferAttribute`, create-offer price descriptions and the exact `/v1/offers/nft/{nftAddress}` parameter. Official documentation: https://github.com/getgems-io/nft-contracts/blob/main/docs/read-api-en.md . The create-offer schema describes price in nano TON. `Offer.profitPrice` is explicitly “Price after all fees and royalties”.

**29/29 sampled live TON offers** satisfy exact integer-nano arithmetic:

`fullPrice = profitPrice + feePrice + royaltyPrice`.

Example, in TON: buyer-paid 4.21 = seller-net 4.1258 + marketplace fee 0.0842 + royalty 0. These are current offer amounts, not a historical sale or guaranteed executable bid. The sample contains only TON; USDT/GRAM scales, aliases and FX remain unverified and are not inferred.

**21 current fixed-price quote observations** (20 on-sale items and one metadata response; not necessarily 21 unique gifts) expose `fullPrice`, `marketplaceFee`, `royaltyAmount` as integer-nano amounts. Example: buyer-paid 3.79 TON, fee 0.0758 TON, royalty 0, derived current seller-net 3.7142 TON. This derivation is explicitly a current listing component calculation. No historical SOLD fee or seller-net is reconstructed from a contemporary listing.

Missing/invalid components remain unknown. Contradictory component algebra is CONFLICT. Explicit zero royalty is retained as zero; an absent royalty is never replaced with zero. Pure helper tests additionally cover nonfinite/fractional/bool values, unsupported currencies and extreme exact integers.

## Active collection offers and restrictions

Three real gift collections returned HTTP 200 with **6, 7 and 16 offers**, respectively. No next-page cursor was returned in those three responses; coverage across all collections and across time is nevertheless explicitly partial. Of the 29 observations:

- 14 are offchain and 15 onchain;
- 11 have attribute restrictions, 18 have none;
- 28 are unexpired at the probe completion clock; one returned offer was already expired;
- all 29 report remaining collection quantity (`maxQuantity > purchasedQuantity`).

The API returning an expired offer proves that list membership alone does not establish current applicability. `finishAt` in these live Offer responses is epoch **milliseconds**. The separate create-offer request schema says seconds; those contracts must not be conflated.

Live restrictions include Model and Backdrop `trait`/`values` arrays. Distinct traits are matched conjunctively; values within a trait are alternatives. Symbol uses the same documented shape and is supported by the strict matcher, but was not present in this bounded live sample. Unknown traits, duplicate trait clauses, ambiguous shape or missing candidate attributes remain unknown/rejected. An onchain collection offer cannot be used for an offchain candidate and vice versa. A collection offer is not automatically applicable to every gift in the collection.

## NFT offers: onchain versus offchain

Native addresses came from real current history, classified using `isOffchain` and independently checked through current NFT metadata:

- **Two onchain CollectionItem NFTs:** metadata HTTP 200; `/v1/offers/nft/{nftAddress}` HTTP 200, empty item arrays in both cases. The ordinary endpoint is available for these native onchain identities. Empty observations do not establish that the entire NFT-offer market is empty.
- **Two offchain OffchainNft NFTs:** metadata HTTP 200; the same ordinary NFT-offer route returned **HTTP 400** for both exact native identities. No error body was stored. This is a bounded offchain route limitation, not evidence that all NFT offers are unavailable and not proof that Special GiftApi is required.

Collection offers therefore provide actual live numeric context; no active NFT-specific offer was observed in this sample. No NFT-offer premium, depth or liquidity value is invented.

## Causality, evidence and limitations

`app/getgems_flow/context.py` selects the latest known version of each offer globally before filtering its currency or identity, preventing an old offer from resurfacing after a correction. It requires knowledge/event clocks no later than as-of, current freshness, native collection/NFT identity, asset domain, unexpired millisecond finish time, exact finite remaining quantity, known restrictions and verified component algebra. Every applicable item carries evidence ID and timestamps. Offer context is always separate from provider SOLD and confirmed executions.

One initial probe formatter encountered a null error payload after its twelfth GET and failed before recording that request's status. The formatter was corrected and five additional GETs completed. Total requests remain 17; 16 HTTP-status records are available. The two offchain HTTP 400 results above are explicitly recorded retests, not inferred statuses. No private response or credential was written during either run.

This audit does not establish bid acceptance, historical execution, gas/transfer costs, historical net returns, market-wide depth, or complete coverage. It does not activate product policy.

Validation: fee-context synthetic tests **34 passed**; focused Ruff and Mypy passed; probe script Ruff passed.
