# Watcher capacity assessment and budget 200

User requests arrival-matching throughput plus backlog drainage. Measurements
from complete UTC hours 05–09 on October 14: 248, 390, 306, 335, 325 gifts first
observed in Telegram listing history; 28–30 gift polls/hour; 10–15 first provider
baselines/hour. These arrivals are newly observed gifts, not newly minted gifts
or verified sales. Partial listing coverage limits generalization.

Queue projection: 4629 tracked gifts, 4586 due. Due checks include repeats;
queue size is not an unprocessed-new-gift count. Two RPCs normally form one poll.
Matching arrivals alone would require 496–780 RPC/hour, excluding repeats,
retries and backlog drainage. Current batch/interval also bounds throughput.
No claim that any such provider request rate is approved or sustainable is made.

Budget increased from 100 to 200 with unchanged request spacing, selection policy,
watch interval, durable reservations and FloodWait cooldown. Live endpoint at
13:43 MSK reports used 100, limit 200, state waiting, no active cooldown. This
confirms configuration, not sustained throughput or backlog drainage. The user's
full queue-drain objective remains unachieved pending capacity observations and
scheduler/selection changes; limits were not escalated until provider failures.

Initial runtime inspection found ports 8000, 8001 and 54339 absent. Existing
mutex-protected supervisors were started, and the existing native PostgreSQL data
directory was started with a fresh log path. No initialization/reset/delete,
Docker action, extra collector, migration or autostart change occurred. Cause
of the prior service shutdown was not established. All three ports recovered.
Existing API supervisor replaced its worker to load budget 200.

73 relevant tests passed; Ruff and Mypy PASS. Timestamped watcher-capacity and
watcher-budget-status JSON files in docs/evidence contain read-only measurements.
