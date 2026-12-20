# Watcher budget: 100 RPC/hour

User-authorized increase from 60 to 100 actual RPC attempts per rolling hour.
Local `.env` updated without displaying credentials; configuration ceiling is 100,
default remains 20. At 13:30 MSK live watcher endpoint reported limit 100,
used 60, state waiting, no active Telegram cooldown. This verifies configuration
loading, not sustained throughput or provider approval of this rate.

Normal full gift poll requires two requests, so maximum nominal capacity is 50
full polls per hour including repeats, before retries/failures. Existing spacing,
watcher interval, durable attempt accounting, single-worker locking, shared Telegram
serialization, FloodWait and cooldown safeguards are unchanged. No stress test
to deliberately trigger provider rate limits was performed.

Existing supervisor replaced only the API worker; no second collector launched.
PostgreSQL, learning worker and autostart unchanged. Relevant PostgreSQL/unit tests:
73 passed. Ruff PASS; Mypy PASS (89 files). Runtime evidence is in timestamped
`docs/evidence/watcher-budget-status-*.json` files.
