# Fragment source-native ask proxy research

The existing DB-only sales research task also audits Fragment observations hourly.
Its separate immutable artifact scope is `fragment:TON:ask-proxy`. No second collector,
network request, canonical gift mapping, execution capability or sales label is added.

Only public `For sale` TON quote proxies with a strict `/gift/name-number` source
subject and coherent observation/ingestion clocks are accepted. This source subject
is not a verified canonical identity or listing execution identity. Both clocks must
be known at the research cutoff. A target requires an actual later quote of the same
subject at/after the horizon, with bounded target delay. Missing subjects are censored,
never zero prices or sales. Late-ingested feature quotes and delayed targets are
explicitly rejected as stale. Partial coverage and future-quote selection bias remain
limitations even when chronology gates pass.

Default horizons are 1h/6h/24h. Frozen features contain only current log ask and
previous known ask momentum. No future value can enter a historical feature. The
dataset has purged chronological train, calibration and validation windows. Existing
LearningPolicy minima apply: 200 train rows, 100 train ticks, seven days; 50 rows,
24 ticks and two days each for calibration and validation. Source-native targets
remain separate from canonical cohort models. Gates run before any CPU fit.

One-CPU deterministic CatBoost regression predicts log ask change. Calibration-only
residuals provide bias correction and an empirical interval. The independent validation
window must beat unchanged-ask persistence by the existing minimum improvement and
pass existing interval coverage. Otherwise the report is REJECTED. No predictive model
is deployed and no probabilities or live predictions are currently emitted: the
stored result is a shadow validation experiment, not a sale or profit forecast.

Reads are bounded to 1000 stored source events and the existing quote capacity.
Truncation/capacity and stale flags are explicit. Artifacts use the dedicated append-only
research table and the existing worker lock/durable hourly bucket. GET status reads
stored artifacts without fitting. Tests cover future knowledge, currency/path validity,
missing future subjects, stale observations, insufficient independent history and a
deterministic actual synthetic CPU fit through unchanged chronological gates.
