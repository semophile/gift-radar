# Narrow marketplace alert link correction — 2026-10-17

Root cause: rendering uses market_links only; the exact originating listing had no independent fallback. Optional cross-market resolution requires canonical proofs for all links, suppresses all items on conflicts and can time out. Missing optional cross-market data therefore removed even a safe originating link.

Fix: resolve the exact originating listing independently, requiring matching listing/gift/source, latest visible listed snapshot, unchanged ask/currency and existing freshness. Validate the exact persisted URL against source/native ID and Telegram slug; reject conflicting/reassigned source proofs. Freeze it in the existing new-alert snapshot, prioritize its button, retain it when secondary lookup fails. No URL construction added. Missing URL records source_link_unavailable internally and does not alter eligibility. Existing renderer remains bounded/mobile and open-only. No historical intent rewrite/resend or dedup change.

Changed: app/alerts/links.py. No schema migration. WATCH/Flip logic, thresholds, collectors/adapters, evidence classification, cooldown and PAPER ONLY unchanged.

Bounded production READ ONLY sample (400 most recent real decisions): Telegram104 decisions/0 WATCH; Getgems151/0 WATCH; Portals63/0 WATCH; Tonnel33/1 WATCH. The Tonnel WATCH latest snapshot has no listing_url (ask19 TON); cannot provide a proven source button. Other-source recent WATCH examples unavailable in this sample; no synthetic WATCH created or sent. These numbers are sample coverage, not full historical alert coverage. Exact missing field: listing_snapshots.listing_url for the sampled Tonnel listing; no guessed Tonnel deep link introduced.

Tests/runtime smoke deliberately NOT RUN following the user's latest instruction to skip checks and finish quickly. Source change formatted only. No test PASS claimed. Safe bot-only reload attempted through existing supervisor; collectors, learning and PostgreSQL untouched.

MARKETPLACE_ALERT_LINKS_PARTIAL: sampled Tonnel WATCH has no persisted exact URL; comprehensive source coverage unverified at user's request.
