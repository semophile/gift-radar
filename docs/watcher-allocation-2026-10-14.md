# Watcher allocation adjustment

Budget remains 200 actual RPC attempts per rolling hour. Prior configured quotas
high/repeat/explore were 2/1/1: 50%/25%/25% when all lanes have eligible candidates.
Full-hour observed first-baseline throughput was 30–42 gifts/hour, while new
Telegram listing-history gifts arrived at 308–446/hour. Newly observed is not newly
minted, and these measurements represent partial coverage.

Explicit local quotas are now 2/1/5: 25% high priority, 12.5% repeat, 62.5% explore.
Explore chooses gifts without a previous successful value poll using existing
attempt-age fairness and cohort selection. High and repeat slots remain reserved;
empty lanes retain existing fallback. Actual first-poll share may differ, since
high-priority gifts may also be unpolled. Selection is not a successful API poll.

This increases first-check allocation, not total RPC capacity. It cannot by itself
match the observed arrival rate or guarantee declining overall queue size.
Pending corroboration, source cooldown, identity rules, as-of clocks, durable RPC
reservations, request gaps, collector interval and append-only history unchanged.
No confirmations or forecasts are promoted because of this scheduling change.

Only .env quota values changed; existing API supervisor replaced its worker, with
one listener and unchanged PostgreSQL/autostart. Defaults in code were not changed.
73 relevant tests passed, Ruff PASS, Mypy PASS. Live selection verification is saved
in timestamped `evidence/watcher-allocation-check-*.json` files.

At 19:18:16 MSK the next scheduled selection allocated 14 candidates: 4 high,
2 repeat, 8 explore; all allocation indexes match the new 2/1/5 cycle. Nine of
these candidates had no previous successful value poll. At 19:19 MSK that run
was still running, with five saved and zero failed; no active cooldown, budget
reported 182/200. This establishes live policy application, not long-term gain.

After 3–6 hours compare first-baseline throughput, oldest first-check age, actual
RPC utilization, failures/cooldowns and main Telegram collector freshness. Repeat
checks remain necessary for discovering changes; total tracked queue is not an
unprocessed-new-gift backlog.
