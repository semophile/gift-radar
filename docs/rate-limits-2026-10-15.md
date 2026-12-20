# Production read-only rate profile — 15 October 2026

The user confirmed the TONAPI **Free** plan. The official
[TonConsole pricing page](https://tonconsole.com/) lists Free REST at **1 RPS**
and Lite at 10 RPS; 5 RPS is not a universal limit. The
[official authorization/limits documentation](https://docs.tonconsole.com/tonapi/)
says issued tokens share the project's plan allowance. Another token does not
provide an independent additional allowance.

## Applied profile

| Setting | Before | Applied |
| --- | ---: | ---: |
| TONAPI_RPS_LIMIT | 0.2 | 0.9 |
| TONAPI_HOURLY_REQUEST_BUDGET | 30 | 3600 |
| TONAPI_MAX_CANDIDATES | 5 | 20 |
| TONAPI_POLL_SECONDS | 300 | 60 |
| TONAPI_MAX_CONCURRENCY | 1 | 1 |
| TELEGRAM_VALUE_INFO_HOURLY_RPC_BUDGET | 200 | 400 |

Exactly 1 RPS was tested first and produced one real HTTP 429. The client honored
the server cooldown. The operating rate was reduced to 0.9 RPS to leave margin
below the documented limit. Its first completed cycle made 32 successful HTTP
requests with no additional 429. This short observation is not a guarantee of
future availability; Retry-After/cooldown handling remains enabled.

The TONAPI hourly ceiling is 1 * 3600 = 3600 actual attempts, including retries.
It is a ceiling, not an hourly traffic target. At 0.9 RPS nominal sustained
throughput is at most 3240 requests/hour before latency, pauses and limited
candidate availability. Cycles sleep for 60 seconds after finishing; they are
not guaranteed to start exactly once per minute. Candidates without verified
identity or with off-chain execution do not trigger speculative blockchain reads.

The application's configurable hourly ceilings were widened to accept the
requested operating profiles. Conservative defaults remain unchanged. These
validation bounds are local controls, not statements of provider entitlements.

## Telegram budget and evidence

The [official Telegram FLOOD documentation](https://core.telegram.org/api/errors#420-flood)
requires honoring FLOOD_WAIT_X. It does not establish a fixed safe hourly maximum
for this account and these read methods. Accordingly, 400 RPC/hour is a bounded
increase from 200, not a claim that Telegram guarantees this rate. No escalation
until failure, extra account, simultaneous session or cooldown bypass was added.

Before the change, the queue had approximately 5232 due targets, and 196/200
rolling-hour RPC reservations were used. Over the preceding eight hours, 710
target attempts yielded 709 saved ValueInfo observations and one failure. No
durable Telegram cooldown event was recorded during the preceding 24 hours.
The 240 generic collector_error events in that interval had code incomplete_scan;
they are not evidence of FloodWait. An unrecorded error remains unknown.

The 400-RPC budget covers watcher owner and ValueInfo calls, including retries:
payments.getUniqueStarGift and payments.getUniqueStarGiftValueInfo. A successful
gift check normally costs two RPCs, so the theoretical maximum is 200 paired
gift checks/hour; retries and other delays reduce it. Telegram listing collector
RPCs are separate and share the existing serialized adapter and source cooldown.

Existing batch size 20, five-minute watcher due interval, allocation weights
2/1/5, per-call pacing and per-gift due times were preserved. Thus the budget
increase does not guarantee that the large queue will immediately shrink.

## Validation and runtime

- Focused pytest: **112 passed, 0 failed, 0 skipped**, including native PostgreSQL
  integration against the dedicated gift_radar_test database only.
- Existing Telegram rolling-boundary/concurrent-last-slot/restart test also runs
  at 400 RPC. Competing callers cannot overrun the final available reservation.
- TONAPI durable failure/restart test also runs at a 3600-attempt ceiling with
  3599 synthetic prior reservations. Only one more HTTP attempt is admitted.
- Ruff: PASS for app, tests and migrations.
- Mypy: PASS, 94 source files.
- Existing supervisors reload the owned API/learning interpreters; neither
  supervisor, native PostgreSQL, autostart nor monitor was replaced. No second
  collector was started. Production history was not reset.
- Learning resumed persisted mature evaluations after restart; its initial
  settlement stage can precede the next public worker heartbeat.

APP_MODE=paper and TONAPI_MODE=shadow remain unchanged. Transfer evidence is not
automatically a sale, verified execution price or eligible production training
label. Marketplace writes, transfers and wallet execution remain disabled.

Sanitized measurements: [before](evidence/rate-limits-before-2026-10-15.json),
[focused test results](evidence/rate-limit-pytest-2026-10-15.json),
[live verification](evidence/rate-limits-after-2026-10-15.json).
