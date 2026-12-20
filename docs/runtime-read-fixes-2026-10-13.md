# Runtime read fixes — 2026-10-13

Confirmed current defects repaired. Collection remains local and paper-only.

## Before and after

| Problem | Before | Repair / verified after |
|---|---|---|
| Learning scopes | Five DBAPIError scopes; repeated 30s SQL timeouts | Last completed cycle at 2026-10-13 18:38:47.051945+00:00: zero technical scope errors; forecasts/evaluations continue |
| Learning lock | Idle transaction held for approximately 18 hours; concurrent index waiting for old snapshots | Session advisory lock uses AUTOCOMMIT. Live lock connection idle with xact_start=null; single worker retained |
| Historical attributes | History selection repeated inside wide semi-join; optional bootstrap timed out | Reuse bounded quote windows; backward per-kind index seeks; materialize distinct bounded attribute IDs before reading payloads |
| Bootstrap capacity | Heavy payloads fetched before refusal; scope could stop before forecasts | Check bounded IDs first. Oversized optional bootstrap is explicitly refused; only genuinely recorded examples remain, baseline forecasts continue |
| Sales status | Whole retained snapshot history ranked for disappearance/relisting every refresh | Rank only causal complete-scan missing candidates. Partial scans remain nonclosing; missing is never automatically sale |
| Identity status | Slow historical quote work despite freshness-only comparisons | Ordered latest decision index and DISTINCT ON; restrict spread-side candidates to unchanged freshness window |
| Coverage | SELECT * history sorting plus >50,000 rows from two observations per listing | Narrow projection, current+previous price/status in one row via LEAD with both clocks filtered first; selected scan IDs only. Guard stays 50,000 states, no sampling/truncation |
| Dataset growth | COUNT DISTINCT and large unused hourly read | Aggregate counts per listing; covering clock index. Monitor requests hours=1; all-history totals/source counts remain unchanged |
| Trained=0 | Training heartbeat had no scopes and absent counters became zero | Missing counters display unknown. Does not imply model deletion; validated=0 remains a history limitation |
| Complete monitor status | Only source/growth presence counted; missing coverage could be hidden | All nine reader responses required for Complete. Unavailable readers remain explicit and retry automatically |

Latest three live rounds (24h growth endpoint): growth [5.566, 1.822, 0.934] seconds; sales [0.408, 0.375, 0.368]; identity [1.816, 0.686, 0.472]. All returned HTTP 200. The monitor uses the smaller hours=1 histogram while retaining exact total counts. Coverage benchmark: HTTP 200 in 3.545s, 18598 historical verified gifts. Current monitor check: all nine readers present, Complete=true.

## Persistence and deployment

Two additive online migrations create three indexes. CONCURRENTLY kept normal ingestion available. Ordinary VACUUM (ANALYZE), without FULL, refreshed visibility/statistics after releasing the old transaction. This did not rewrite raw facts or reset PostgreSQL.

Existing supervisors controlled-replaced API four times and learning three times as successive live checks exposed remaining defects; no additional collector was launched. PostgreSQL PID 15524 and supervisors 3520/22588 retained. One listener on each port 8000, 8001, 54339; one visible monitor. Monitor was relaunched to load changed PowerShell functions; its since-start growth baseline consequently restarted. Autostart, .env and Docker were untouched.

All 200 sampled immutable raw rows remained byte-equivalent by row JSON hashes through final updates. Append-only/as-of tests also pass. Freshness 900s, skew 300s, RPC 20/hour, watcher quotas, policy thresholds and trading mode unchanged. New receipts/provider SOLD were not converted into sale labels.

## Validation

Final full pytest: 1297 passed, 1 skipped, zero failed. Skip: local Redis integration unavailable; native PostgreSQL integration enabled in the dedicated gift_radar_test database. Known Pyrogram dependency deprecation warning. Targeted tests: 68 passed. Ruff PASS; Mypy PASS (89 app files). Windows PowerShell 5.1 parsing, ASCII, real read-only API, training-without-scopes, missing-coverage, offline/recovery and GET-only monitor checks PASS.

## Remaining data limitations

Validated models remain zero; chronological requirements have not been reduced. Scans remain partial. Oversized optional bootstrap is unavailable under existing safety caps rather than silently truncated. Identity conflicts remain quarantined (4). Latest Tonnel rejection counts by reason: {'excluded_premarket': 1, 'collection_mismatch': 5, 'excluded_dutchAuctionData': 1}; collection mismatches and unsupported auction/premarket records are rejected rather than coerced. These retained quality indications are not evidence of a collector crash.

Continue the existing safe accumulation. This verification demonstrates present operation; it does not promise future API availability or profitable forecasts.

Evidence: read-fixes-final-summary.json; read-fixes-full-validation.json; read-fixes-predeploy-validation.json; read-fixes-live-verification.json; read-fixes-monitor-live.json; read-fixes-processes.json; read-fixes-raw-control.json; read-fixes-vacuum.json. Earlier diagnostic failures/transition measurements are retained separately.
