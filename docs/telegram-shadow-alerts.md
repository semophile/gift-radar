# Private Telegram shadow alerts

The Bot API service is a presentation layer over immutable prospective Flip decisions.
It has no marketplace client, collector lifecycle hook, trading method, wallet or key.
The existing 400/hour MTProto watcher policy and learning/validation gates are unchanged.

## Local operation

Run from the project directory:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\start-alerts.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\stop-alerts.ps1
```

The private bot has its own supervisor, mutex, PostgreSQL advisory lease and loopback
service on port 8002. Start/stop scripts validate owned PIDs and creation times. They
cannot stop collectors, learning or PostgreSQL. Existing Windows logon/autostart entries
were not changed; starting the bot after a Windows reboot uses the command above.
Process failures restart after 10 seconds; an internal bot worker failure retries after
30 seconds. Configuration absence/disabled mode leaves core services running normally.

Secret configuration uses the existing ignored `.env`, through isolated `AlertSettings`:

```dotenv
FLIP_ALERTS_ENABLED=false
FLIP_ALERTS_BOT_TOKEN=
FLIP_ALERTS_CHAT_ID=
FLIP_ALERTS_MIN_DECISION=WATCH
FLIP_ALERTS_COOLDOWN_SECONDS=3600
FLIP_ALERTS_OUTCOME_UPDATES=true
FLIP_ALERTS_MAX_HOURLY_SENDS=12
FLIP_ALERTS_SMOKE_TEST_ONCE=false
```

Live local deployment has its token/chat configured privately and is enabled. The
administrator must press Start once: Telegram bots cannot initiate a new private chat.
`/status` describes operation; `/performance` describes sent forward alerts only.
Russian messages explain PAPER ONLY: observation/simulation, without purchases or sales.

## Delivery and immutable records

`app/alerts/` reuses httpx, `SystemEvent` append-only history and existing checkpoint
projections. No new tables/dependencies. Migration `f1152026a0201` adds four partial
indexes concurrently, without rewriting snapshots. Production/test migrations applied.

- Only existing WATCH or STRONG_WATCH decisions qualify. SKIP/unavailable never qualify.
- Activation establishes a prospective watermark. An indexed eligible stream with an
  anti-join of handled decision IDs catches late commits without repeatedly scanning
  market/history tables. No historical-alert backfill or rescoring.
- A database unique index covers `(chat_ref, decision_id)` for intents/suppressions.
  Cross-process ownership is guarded with an independent session advisory lock; claim
  transactions lock outbox projections before sending. Ownership connections are physically
  closed on exit, including failed initialization, so session locks cannot leak into pools.
- Exact text/keyboard and bounded evidence are frozen before sending. Decision/gift/listing,
  quote clocks, cutoff, upstream reasons/risks/score/confidence/versions and notification
  policy remain in the immutable intent. Chat identity is digested; credentials are absent.
- STARTED is committed before HTTP. Acknowledged delivery records the Telegram message ID
  and timestamp separately. Original alerts/decisions are never edited.
- **External exactly-once delivery is unavailable:** Telegram has no send idempotency key.
  A read/write timeout, malformed acknowledgement or crash during POST becomes UNKNOWN;
  it is not automatically resent. This prevents duplicate spam at the cost of possibly
  missing a notification. Definite connection failures/acknowledged rejections can retry.
- Defaults: 2 seconds between Bot API request starts, 3 sends/cycle, 15-second work poll,
  maximum 12 proactive alert/follow-up attempts/hour, 5 attempts. Commands share pacing.
  Backoff starts at 5 seconds, caps at 300; Retry-After can be longer and is persisted.
  A `/start` can unblock a definite CHAT_NOT_READY rejection. Expired alerts are not sent.

Telegram traffic goes only to `api.telegram.org`; all recipients are restricted to the
configured private chat and administrator. Polling accepts only private messages/callbacks
from that administrator. No public subscriptions. Only getMe/getWebhookInfo/getUpdates,
sendMessage/sendPhoto/answerCallbackQuery are allowed. HTTP logging is suppressed because
Bot API embeds the credential in its URL; errors contain safe reason codes only.

## Notification frequency, not strategy

`shadow-notification-frequency-v1` suppresses identical research state even after cooldown.
Routine changes wait 3600 seconds. Configurable material changes can bypass that cooldown:
10% observed ask decrease (same currency), WATCH → STRONG_WATCH, 5 new logical comparable
evidence items, 3 additional verified-price gifts, a 50% observed competition reduction
from at least 4, or changed recorded risk evidence. Partial competition is explicitly
labelled. Unavailable trend data is not invented. These rules never change an upstream
decision, score, price/freshness gate, learning threshold or validation rule.

## Buttons and causality

Why / Comparables / Visual / Outcome / Status use frozen or precomputed bounded data.
Callbacks are validated, chat-scoped and replay-safe; at most five comparables/neighbours
are displayed. Open gift is omitted unless the exact safe listing URL was already stored.
No guessed URLs, buy/sell buttons or marketplace actions.

Visual context uses canonical cached assets/descriptors known at decision cutoff. It is
the existing deterministic 32D color descriptor, not CLIP or trained aesthetic preference.
Monetary aesthetic premium remains INSUFFICIENT_HISTORY. Public canonical image references
can be reused; image payloads are never copied into quotes or alerts.

After an acknowledged real alert, bounded DB-only tracking appends later observations.
Only the original listing's future snapshots and already persisted canonical evidence
are consulted. Both observed_at and ingested_at must be <= the observation cutoff, and
source event times must be after the alert. Original upstream freshness policy is reused.
There are no extra marketplace, Telegram marketplace or TONAPI requests.

Provider SOLD, official last-sale reports, owner changes and TONAPI transfers are separate
observations. They do not imply execution. Only the existing shadow verifier's explicit
EXECUTION_VERIFIED + execution_confirmed verdict counts as execution; a verified amount
and currency are independently required for its price. Missing/stale observations are
CENSORED_UNKNOWN, not sale=false; explicit missing_unconfirmed is not a sale. Return to an
earlier ask creates a new append-only transition rather than overwriting/deduplicating it.

Horizons are 1h/6h/24h/3d/7d after **actual acknowledged sending**. If a poll/restart misses
a horizon, evaluation uses data known at that horizon, never evidence from the later poll.
Follow-ups reply to the original Telegram message and retain their own observation cutoff.
Coverage is partial; comparable market movement and unsupported outcomes remain unavailable.

## Performance and monitor

The precomputed report includes only acknowledged real forward alerts, excluding TEST,
commands, unsent/uncertain deliveries. Bounded samples: 200 alerts and 2000 outcome records,
with an explicit overflow/partial flag. Grouping records sample size, mature horizon
availability and evidence availability per original reason. Ask changes are proxies,
not profit/PnL/ROI; PAPER PNL remains unavailable. Zero alerts does not prove a bad/good model.

`GET http://127.0.0.1:8002/alerts/status` reads one checkpoint, starts no worker and writes
nothing. Status refresh is bounded to once/minute with four local GETs, separate from
commands and the 30-second visible monitor. Monitor adds only this lightweight GET; a
bot failure does not change the core API/collector availability indicator. Day counts
explicitly use UTC; sent-24h counts are rolling. Delivery failure counts include recovered
attempts such as the initial CHAT_NOT_READY response, rather than hiding those events.

## Verification

Sanitized live evidence: `docs/evidence/telegram-shadow-alerts-live-20261015T124005Z.json`.
Bot identity/webhook access evidence was saved separately, without credentials. Live TEST
was acknowledged once; real Why/Status/Comparables/Visual clicks produced responses.
Bot-only restarts retained exactly one original TEST acknowledgement. All four existing
collectors remained alive/partial; core API/learning PIDs and settings remained unchanged.
At the evidence cutoff, all 347 core decisions were SKIP: real forward alerts = 0.

Tests cover eligibility, dedup/concurrency, cooldown/material changes, uncertain delivery,
429/backoff, private allowlists, redaction, callback bounds/replay, read-only status,
immutable history, late commits, stale/future-ingested observations, transfers != executions,
causal horizon replay, return-to-prior-ask transitions and real PostgreSQL JSON grouping.
The SQL grouping issue found during live verification was fixed before final deployment.

Final check totals and monitor/runtime receipts are recorded in the evidence JSON after
the final full suite completes. Optional Redis integration is skipped when Redis is absent.

Primary protocol references: [Bot API](https://core.telegram.org/bots/api) and
[Telegram bot FAQ](https://core.telegram.org/bots/faq).


## Final verification receipt (2026-10-15)

Final verdict: **TELEGRAM_SHADOW_UX_READY**. User confirmed the simplified interface is understandable.

- Full pytest: **1459 passed, 1 skipped**, 1 upstream Pyrogram deprecation warning; 675.08 seconds.
- Focused alert / UX / PostgreSQL suite: **88 passed**.
- Ruff: **PASS**. Mypy: **PASS**, 119 source files.
- PowerShell 5.1 mock parsing/rendering/recovery regression: **PASS**.
- Full live monitor completeness: **PARTIAL**. Optional existing core read endpoints still exceed the bounded monitor read window. This was not hidden or repaired by changing collector/query/timeout policies.
- Private bot live status: **ONLINE** after bot-only restart; collector API and learning health HTTP 200. Core collector, learning and PostgreSQL PIDs unchanged.
- One earlier explicitly authorized TEST remains acknowledged once after restart. No automatic TEST; no real WATCH alerts existed at this audit cutoff, so real WATCH delivery is not claimed.
- Exact Getgems item route verified on two public collected items; current canonical Snoop Dogg link resolved from live PostgreSQL. One optional Fresh Socks read exceeded its bound. Portals/Tonnel links without persisted verified URLs remain omitted.

Sanitized final receipt: [telegram-shadow-ux-final.json](evidence/telegram-shadow-ux-final.json).
The known optional monitor read-timeout limitation is separate from the healthy bot precomputed status backend.
