# Coverage repair and Fragment research — 2026-10-12

## What changed

The sales watcher previously restarted its allocation at zero on every run. Small
batches repeatedly revisited the priority cohort and starved bootstrap coverage.
Allocation now advances from the durable attempt ledger; equally urgent bootstrap
candidates prefer collections with less observed coverage. Existing hourly RPC
limits, backoff and strategy thresholds are unchanged. After deployment, live
coverage advanced from 11 to 12 unique gifts, out of 3,449 known verified gifts.
This is a coverage fix, not proof of any additional sale.

Fragment public research runs inside the existing collector service, with at most
four ordinary public GETs per hour. Restart reservations prevent request bursts.
The first stored observation contains 60 source-native ask proxies and two distinct
historical reported sale claims. Transfers and repeated reports are not new sales.
Telegram-to-Fragment identity verification and transaction execution proof remain
unavailable; these observations are excluded from canonical sales labels.

The existing learning service now also runs independent hourly sales research and
Fragment ask-proxy research. Its separate append-only artifacts preserve audit
history. Fragment targets require a later observed quote for the same source
subject; disappearance never becomes a sale or negative training label. Actual
HTTP request latency is preserved: inner quote time can precede the completed
observation, while both knowledge clocks must pass the as-of cutoff. Conflicting
quotes at one timestamp are rejected explicitly; repeated identical quotes keep
their earliest ingestion time. Log differences avoid overflow for extreme ratios.

## Honest learning boundaries

Existing minimum history/sample requirements remain in force. Chronological
training, calibration and validation are separated, with targets purged across
boundaries. A bounded CPU CatBoost candidate must beat persistence on holdout
metrics. Fragment research is source-native and partial, with no deployed model,
sale probability, executable valuation or profit claim. A single hourly observation
cannot train a useful forecast. Current sales audits and Fragment research report
`INSUFFICIENT_HISTORY`.

Confirmed sales remain zero because no new official sale transition or execution
receipt has been observed in the covered cohort. Historical reports, active asks,
owner changes and missing listings cannot justify increasing that counter.

## Runtime and read models

- `/value-info/coverage`: as-of coverage, cohort and source diagnostics.
- `/sales/research-status`: stored hourly audits, freshness and insufficiency.
- `/fragment/status`: public observation counts and source ask-proxy audit state.
- `/fragment/observations`: separated public quotes and historical claims.
- Visible monitor: watcher coverage, poll counts, sales audit and Fragment status.

All reads are DB-only. No second collector, trading, wallet, notification or VPS
service was added. PostgreSQL and existing autostart entries were preserved.
The original collection window still ends **2026-10-15 00:57:35 Europe/Moscow**.

Live evidence: [coverage-fragment-learning-live.json](evidence/coverage-fragment-learning-live.json).
Checks: [coverage-fragment-learning-validation.json](evidence/coverage-fragment-learning-validation.json).
The rolling accumulation report remains
[collection-72h-report.md](evidence/collection-72h-report.md).
