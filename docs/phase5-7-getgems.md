# PHASE 5.7 — Getgems read-only integration

Latest user authorization supersedes the earlier research-only restriction.
Ordinary ReadApi is authorized; Special GiftApi and all trading/write methods remain excluded.

## Real evidence

Nine verified mappings: Victory Medal, Surge Board, Fresh Socks, Perfume Bottle,
Pretty Posy, Mousse Cake, Liberty Figure, Jingle Bells and Snoop Dogg.
Each uses an existing Telegram anchor and two independently checked official gifts
with matching number, title and all three attributes. Lucky Locket is unresolved.
Proof: evidence/phase5-7-mapping-research.json.

Listings smoke: 1,343 normalized listings, stratified sample 150 gifts.
History, NFT history, offers, attributes and statistics returned real responses.
Nine collection offer endpoints yielded 72 offers. Offers are observed quotes,
not guaranteed executable bids. FullPrice nanoTON becomes Decimal TON for asks.
Auction and non-TON quotes remain separate evidence.

## Runtime and persistence

GETGEMS_API_KEY is private in .env. GETGEMS_ENABLED enables one additional source
inside the existing API process. Existing supervisors and collectors are reused.
Two pages per scope by default; evidence interval 60 seconds, offers every five
minutes, attributes and statistics hourly. Seven-day historical backfill retains
frozen interval/cursor checkpoints until pagination finishes. Scans stay partial.
Shared host limiter enforces at least one second between requests. Rate-limit
cooldowns and cursors survive restart. Source locks isolate failures.

Migration f1132026a0101 adds append-only marketplace_evidence and mutable
marketplace_checkpoints. Existing history is preserved. Replay keeps first
knowledge time. Corrections are revisions of one event and do not inflate SOLD.
Fixtures omit credentials and owner identities. GET allowlist excludes writes,
Special GiftApi, wallets and transfers; redirects and environment proxies disabled.

## Analytics and learning

Verified asks enter floors, comparisons, robust valuation, signals and
ask-learning-v2-getgems (18 features). Training examples are filtered by feature
count and model version; old history and forecasts are retained. Both observed_at
and ingested_at govern as-of calculations. Thresholds remain unchanged.
Current analytics use the exact compact attribute reader to avoid reloading old
attribute repetitions. Learning checks minimum unique-gift sample eligibility
before its cohort capacity guard: sparse combinations cannot block valid
collection/model cohorts. The sample and capacity thresholds are unchanged.
Live frame verification: 130 Fresh Socks cohorts, 129 include Getgems.

Provider SOLD, transfer, mint, sale changes and offers are stored separately.
Provider SOLD is not an independently verified execution and is not a verified
sale training label. Provider statistics are unverified aggregates, not factual
liquidity or verified trading volume. Sale-model validation and profitability
remain unavailable until sufficient independently verified chronological data.

## Read APIs and artifacts

GET /getgems/status and /getgems/evidence expose sanitized bounded evidence.
Existing analytics/research/learning APIs consume verified asks. The visible
monitor adds Getgems collector status and a separate provider SOLD counter.

Actual evidence and verification:
- evidence/phase5-7-live-listings-smoke.json
- evidence/phase5-7-evidence-endpoints-smoke.json
- evidence/phase5-7-validation.json
- evidence/phase5-7-runtime.json
- evidence/phase5-7-learning-live.json

Validation: full suite 1,272 passed / one Redis integration skipped; after final
learning corrections, all 35 learning/PostgreSQL/Getgems analytics checks passed.
Ruff and Mypy passed; PowerShell 5.1 monitor checks passed.

Final live check at 2026-10-12 23:09 UTC: 7,816 Getgems listing snapshots,
12,262 evidence records and 1,009 distinct provider SOLD reports. Of 951 new
version forecasts, 901 already contain nonzero Getgems features. All four source
workers have live heartbeats, and the four-market comparison returns HTTP 200.
The monitor is one visible PowerShell instance; existing supervisors and native
PostgreSQL are preserved. No second collector or marketplace write was started.

Official sources: https://api.getgems.io/public-api/docs and
https://github.com/getgems-io/nft-contracts/blob/main/docs/read-api-en.md .

Known limits: partial coverage, unresolved collections, expiring offers, unverified
provider receipts, unknown fees/FX and insufficient post-integration holdout history.
No trading or profit guarantee.
