# Runtime check — 20 October 2026, approximately 21:30 Moscow

## Incident and repair

Collector/API services 8000, 8001 and 8002 were available. Presentation 8010 and ngrok 4045 were unavailable; the prior supervisor status file was stale and its recorded processes were absent. Exact cause of termination is not established. The earlier Startup-only deployment did not maintain live availability.

Registered and started independent scheduled task `GiftRadarMiniApp`: current-user interactive logon, limited privilege, no execution timeout, restart on failure, duplicate instances ignored. Task Scheduler launches the presentation/tunnel supervisor independently of this terminal. Existing collector/bot autostart was not modified. The supervisor remains single-instance; the previous dedicated Mini App Startup shortcut cannot start a second instance.

After repair: task Running, signed presentation API returns 403 without authentication both locally and through the same persistent ngrok URL. This confirms service restoration and rejection of unauthenticated requests; owner UI was not retested during this check. No reboot performed; long-term uptime is not guaranteed by this short check.

## Today's results and limits

- Production alert bot ONLINE, no error, delivery_failures=0, sent_today=0, watch_today=0, strong_today=0. Its daily counters use UTC, not Moscow calendar boundaries. At first check decisions_today=12,917; these are decision records/evaluations, not unique NFTs or sales.
- Latest liquidity cycle is fresh and SHADOW_RUNNING. Bounded sequential funnel: 814 evaluated, 808 fresh, 182 policy-evaluated, 0 passed liquid_collection, 0 eligible/WATCH. This is a partial rotating sample, not the full market.
- Native calibrated collections=1. Economic status EDGE_NOT_YET_TESTED. No policy thresholds were changed.
- Last completed learning count reported 192 trained / 0 validated at 12:53:13 Moscow; current reported event evaluating. This is an old completed-cycle count, not evidence of ongoing model quality or successful validation. This check did not diagnose that worker's current progress.
- Existing 14:41 Moscow research audit: 123 registry collections, 113 with at least one observed provider SOLD in 24h, median 9 provider SOLD per collection/24h but median 0/1h, only one calibrated collection. Conclusion INSUFFICIENT_EVIDENCE_TO_REDESIGN; broader research variants were not activated in production.
- `/getgems/status` returned 503 on one read although worker health and liquidity/history checkpoints were fresh. This remains a read-endpoint limitation; collector health alone is not claimed to prove all read models work.

No measured trading edge or profit is established. Provider SOLD is not automatically verified on-chain execution. Zero delivered alerts presently follows zero eligible WATCH, not a recorded Telegram delivery failure.

Machine-readable sanitized current evidence: `docs/evidence/runtime-check-2026-10-20-evening.json`.
