# Sales watcher budget increase

At the user's request, the local Telegram sales watcher budget was increased from
20 to 60 actual RPC attempts per rolling hour. Configuration default remains 20;
the explicitly configured local value is 60. Validation permits at most 60.
The live `/coverage/watcher-queue` endpoint reported `hourly_limit: 60`,
`rpc_used: 20`, state `waiting` at 07:27 MSK on October 14.

Each full gift poll normally requires two official read-only Telegram RPCs:
`payments.getUniqueStarGift` and `payments.getUniqueStarGiftValueInfo`.
The budget includes retry attempts and remains durable across process restarts.
60 RPC/hour permits at most approximately 30 full polls, including repeated polls;
it does not guarantee that the worker will use every slot or confirm more sales.
This is our configured budget, not a claim about Telegram's provider limit.

No active source cooldown was present before the change. The last eight watcher
runs completed without errors. Request spacing, five-minute watcher interval,
shared Telegram serialization, durable RPC reservations, FloodWait handling,
source cooldown persistence and identity/sales confirmation gates were unchanged.
No additional collector or watcher was launched. Only the existing API worker was
replaced under its existing supervisor. PostgreSQL, learning worker and autostart
were untouched. `.env` remains Git-ignored; credentials were not displayed.

Validation: 73 relevant tests passed, including PostgreSQL budget/persistence
checks; Ruff PASS; Mypy PASS (89 source files).
See `evidence/watcher-budget-full-validation.json` and the timestamped
`evidence/watcher-budget-status-*.json` read-only measurements.
