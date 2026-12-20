# Transaction watcher V2

The existing Telegram watcher uses the same adapter, persisted ValueInfoAttempt ledger, advisory lock and hourly RPC ceiling. No new process or RPC allowance is introduced. Owner/value checks each reserve before the request; retries reserve again. Existing source flood-wait cooldown and target exponential failure backoff remain authoritative.

## Allocation

Configuration: telegram_value_info_high_quota=2, telegram_value_info_repeat_quota=1, telegram_value_info_explore_quota=1. These are weights, not trading thresholds. The interleaved cycle is high, repeat, explore, high: 50% urgent eligible candidates, 25% repeated baselines, 25% never-polled discovery whenever those pools are populated. Empty lanes borrow available candidates. The cursor counts distinct run/gift pairs from the persisted RPC ledger; batch size one and restarts cannot reset exploration. Twenty RPC/hour gives at most ten paired successful checks/hour before retries, so nominal exploration is only 2.5 newly baselined gifts/hour. This is deliberately slow and safe, not a coverage guarantee.

Eligible candidates come from the existing bounded verified Telegram target pool plus bounded oldest-baseline revisit pool. The queue is a bounded evaluated candidate pool, not all-time known market coverage. Partial disappearance never becomes a priority event. Complete disappearance remains a candidate requiring independent official evidence, never a sale.

telegram_value_info_repeat_seconds=3600 establishes persisted next_due_at. Existing 300-second per-gift minimum gap and exponential failed-attempt backoff dominate selection. New proven reprice/signal/owner evidence may bypass a repeat due time but never the minimum attempt cooldown or global ledger budget.

## State and audit

value_watch_states is a mutable operational projection. value_watch_state_events is append-only, includes both knowledge clocks, and records queue changes, selected WHY, priority and due time. Historical/as-of API reads must use events, not the mutable projection. Unchanged candidate evaluations do not append duplicate queue events. A run/gift result key is idempotent. Existing immutable official sale/owner/value snapshots remain the source of truth; this projection never manufactures sale evidence.

State stores prior provider last-sale date/amount/currency, baseline timestamp, actual successful snapshot count, next due time, priority reason, listing status/native ask/currency, price-change time, partial/complete seen timestamps, pending corroboration reason and expiry. Selection audit says selected=true; unselected queue entries say selected=false.

## Deterministic decay

Every unchanged successful check and every elapsed configured decay interval lowers candidate priority by 15 points, bounded to avoid negative priorities. A fresh repricing event re-elevates it. Pending ownership/disappearance corroboration expires after six hours; unchanged queue evaluation does not extend the deadline. Owner changes are observed independently and become pending corroboration, never execution. Stale listings cap priority at 20 before pending corroboration decay. Neither activity nor sparse official claims are described as measured liquidity.

No model, opportunity threshold, fee assumption, collection runtime, wallet access, or marketplace write endpoint is changed.

## Identity/comparable research targeting

Watcher V2 additionally reads the existing persisted canonical ask evidence (no network requests). Only CANONICAL_CONFIRMED, dual-clock-known, fresh TON/XTR quotes are eligible. CPU calculations run via asyncio.to_thread. A bounded sample of at most min(bootstrap candidate capacity, 2000) quotes prioritizes the evaluated verified targets, then newest quotes; it is explicitly partial and cannot establish full-market coverage.

Fresh same-gift native-currency aligned spreads add P1 priority 85 and WHY canonical_same_gift_observed_spread_not_arbitrage. B/E hierarchy comparables are evaluated separately; sample size must satisfy existing analytics_min_comparables, quality must meet configurable telegram_value_info_comparable_quality_min (default0.05), and cohort time skew must satisfy existing analytics_max_skew_seconds. Such targets receive P1 priority80. The low-ask tag uses the existing analytics Policy.anomaly_discount_fraction (20%); no PHASE4 threshold changes and no opportunity score modification. A quality-qualified comparable tag is research observation priority, not a strong underpricing claim or trading action. Probable/conflicting identity, stale/future observations, skewed sources and cross-currency prices cannot create these tags.

Exploration lane orders by oldest known listing discovery and least recent target attempt before priority. Continuous newly observed high-priority listings therefore cannot push out an old never-polled discovery target indefinitely. Selected/updated queue projection lookups reuse the existing bulk-loaded state map rather than querying every gift individually.

## Semantic event clocks (correctness hardening)

Queue refresh knowledge time is deliberately separate from priority_event_at/key. The event key identifies actual listing id, native currency, status and price; identical new snapshots preserve the original event clock. Newly discovered listings use first_seen; a never-checked listing is therefore not permanently P1. New real price/status changes, fresh stored signals, owner changes and qualifying research reason changes establish new semantic events. Time decay uses the preserved semantic clock rather than the mutable projection update time. Normal repricing is P1 (85); a >=20% relative change using the existing analytics anomaly_discount_fraction is P0 (90). Price comparisons are partitioned by native currency, so Telegram TON/XTR observations cannot manufacture repricing. Pre-existing baseline/count/provider quote fields are initialized from bulk dual-clock snapshot statistics when a gift first enters the persisted queue.
