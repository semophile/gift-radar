# Gift Radar: bottlenecks audit, 13 October 2026

Read-only collection continues. No database reset, Docker changes, autostart
changes, additional collector, trading, credential export or threshold reduction.
Two controlled replacements of API worker 8000 used the existing supervisor.
Learning worker and PostgreSQL remained running. No migration was needed.

## Identity

Before: /identity/status returned HTTP 503 identity_capacity_exceeded in 5.598 s.
The database contained 20,595 listing/currency subjects, exceeding the global
20,000-object reader limit. Nine reconciliation failures were recorded in the
preceding day. This was an actual capacity failure, not simply a monitor timeout.

Changes: reconciliation works in bounded transactions per collection; a failed
collection does not prevent the following collections. Status counts are SQL
aggregates using a shared latest-evidence CTE, rather than Python materialization
of every market subject. Cross-market readers load only gifts observed in more
than one source at the cutoff. Comparable readers use the target collection.
Existing capacity limits remain for bounded detail reads. Both knowledge clocks,
current snapshot authorization and attribute-conflict checks remain enforced.

After: live HTTP 200 in 1.011 s, 13,474 confirmed source/gift mappings and 227
cross-source gifts. Fresh simultaneous spreads remained zero at this cutoff;
historical mappings do not imply a fresh executable opportunity. The monitor's
eight-second identity timeout did not need to be increased.

## Tonnel

Controlled read-only sample: 60 records across three affected collections,
7 rejected (11.67% of this sample, not the entire marketplace):

| Scope | Received | Rejected | Reasons |
|---|---:|---:|---|
| Lucky Locket | 20 | 3 | premarket |
| Mousse Cake | 20 | 2 | collection mismatch |
| Jingle Bells | 20 | 2 | one collection mismatch, one Dutch auction |

No parser defect was demonstrated in these records. All seven remain excluded.
Previously every exclusion was labelled malformed_records. New persisted quality
contains received, accepted_unique, rejection_fraction and rejected_by_reason.
The reason map is a JSON string, matching the existing flat quality contract.
Excluded market types are labelled excluded_records; genuine collection/shape/
price/attribute violations remain malformed_records. Scans remain partial.

The subsequent persisted live cycle covered nine scopes: 180 received records,
seven rejected (3.89%). Rejections remain visible and are not silently accepted.

## Telegram watcher

The identity capacity failure also blocked optional research-target selection
before any watcher RPC. The last successful poll was at 01:50 Moscow; collection
resumed at 03:03:38 Moscow after the fix. Research reads now use fresh observations
in relevant collections. If research still exceeds capacity, verified baseline
selection continues and records a safe diagnostic event.

Live verification: ten attempted polls, ten saved, zero failures; value snapshots
increased from 184 to 194. The maximum rolling-hour RPC ledger count remained 20.
Evidence: evidence/watcher-runtime-after.json.

Before audit: 256 identity RPCs and 164 value-info RPCs over 24 hours; no repeated
same-method RPC within a run/gift attempt. There were 92 malformed response
failures across 52 gifts. Of 164 owner observations, one recorded an owner change.
These owner reads protect identity and provide corroboration; they were retained.

Each successful owner + value poll consumes two RPCs, giving a theoretical
maximum of ten complete gift checks per hour within the existing 20 RPC/hour
budget. Repeats, high-priority checks and failures reduce new baseline throughput.
A queue of about 2,780 gifts cannot be fully covered in 72 hours at this budget.

Confirmed allocation defect: in the explore lane, discovery age outranked last
attempt, allowing an old failed gift to precede never-attempted gifts repeatedly.
Explore now orders never-attempted gifts first, then least-recently attempted,
with discovery age retained for ties. High/repeat/explore quotas stay 2:1:1;
backoff, decay, RPC reservation and restart-persistent allocation are unchanged.

Future malformed owner failures record only the fixed parser stage: identity,
owner, attributes, native_asks or canonical. Historical failures lacked that
field; their precise cause is unavailable and was not guessed. This diagnostic
uses the existing budgeted calls, without extra Telegram probes or raw responses.

## Getgems history mapping

The detailed audit contained 1,459 distinct provider SOLD events:

| Classification at observation | Events | Share |
|---|---:|---:|
| Existing verified canonical gift | 204 | 13.98% |
| Verified collection, gift absent from inventory | 1,230 | 84.30% |
| Unverified collection | 25 | 1.71% |
| Recorded identity conflict | 0 | 0% |

Nineteen unresolved SOLD records have a possible inventory match discovered
later. This is labelled a current candidate, not verified knowledge at the original
observation. Raw history was not rewritten. Offers and collection metadata are
not counted as unresolved gift transactions. Provider SOLD remains separate from
independently confirmed executions; none becomes a verified sale training label.

## Learning and baseline

At the detailed cutoff: 4,476 v2 forecasts, zero mature v2 forecasts. The first
one-hour forecasts cannot be evaluated before their target time; six-hour and
24-hour targets require correspondingly longer observation. Getgems features are
already present in saved live forecasts and remain separate from sale labels.

Final refresh: 8,711 v2 forecasts, 1,295 past their target time; 37 available
evaluations and 16 unavailable future cohorts. Maturity therefore started during
this audit, but does not establish validated model performance. Updated evidence
is in evidence/bottlenecks-detail-after.json; the original cutoff is preserved.

Latest v2 reports had zero to 28 independent hourly ticks, with reasons including
insufficient_history_for_two_independent_validation_windows and
not_enough_mature_labels_or_independent_ticks. Validated: 0 is therefore expected.
Current minimums include 100 training ticks and 24 validation ticks plus purging
and two chronological folds. Three days alone cannot satisfy those requirements.

Older v1 forecasts had 8,719 available evaluations and 17,044 unavailable future
cohorts; unavailable is not interpreted as a sale. Dimension-separated hourly
macro comparisons include experimental errors 0.20639 vs baseline 0.19773 and
0.27505 vs 0.25770, as well as 0.14313 vs 0.14339. These examples do not establish
a consistent advantage. Full collection/currency/horizon/version breakdowns are
in the detailed evidence; no aggregate is presented as trading profitability.

## Verification and next action

Full pytest: 1,281 passed, one Redis integration skipped. Focused checks:
362 passed, including native PostgreSQL, as-of, append-only, rejection safety and
watcher allocation tests. Ruff and Mypy passed; PowerShell 5.1 monitor checks passed.

Evidence files: evidence/bottlenecks-before.json, bottlenecks-after.json,
bottlenecks-detail.json, tonnel-rejections-live.json, identity-read-candidate.json,
bottlenecks-validation.json and bottlenecks-focused-validation.json.

Continue collecting through the current window, ending 15 October 00:57 Moscow,
then review actual mature evaluations. For validation under the present policy,
plan roughly one to two weeks of chronological history, without assuming it will
beat the baseline. Next useful improvement, after evidence is available: address
the observed owner parser failure stage and add a causal append-only resolution
layer for late Getgems identity candidates. Do not lower thresholds to get trades.
