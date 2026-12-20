# Getgems empirical calibration — completed provider window

Cutoff: `2026-10-19T12:39:08.096617+00:00`. Calibration ID: `0782f89b1981a8e116a854c6a5f385d738d71849a031bc9695b4ffe6297ee161`.

123 official registry collections; 24 cursor-certified closed hours each; 1,338 observed provider SOLD events. Cursor completion certifies the declared provider response window, not independent executions, absence of late reports, or the entire market. All loader caps are false. Prices/volume below are TON only; USDT is not converted.

## Distribution and proposed guards

| Native collection | SOLD | Hourly p25 / median / p90 | Median inter-sale sec | Distinct known buyers | Observed inventory | Proposed sales/h | Proposed discount | Quote-age diagnostic sec |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7` | 116 | 3.00 / 4 / 7.00 | 443.0 | 77 | 170 | 3 | 3.438% | 268 |
| `EQDc08YxzZWtlKAohSybNc3kXAkAPPtHch-jY_E6KMQ3b1mn` | 110 | 2.00 / 3 / 10.10 | 303.0 | 61 | 177 | 2 | 2.905% | 138 |

Only two proposals are data-ready. They remain PROPOSED_REQUIRES_VALIDATION and PAPER_ONLY: no live execution and no demonstrated trading edge. Existing structural minimum of two hourly sales was retained; it is a design constraint, not an empirical discovery. No .env thresholds changed. The runtime may use a frozen proposal for prospective shadow decisions only.

Derivation: ceil(within-collection hourly p25), p75 among observed positive discounts to robust SOLD comparable median, existing minimum comparable requirement 3. Positive-discount selection is explicit: this is not the p75 of all discounts. Quote-age p90 is descriptive and clamped by the existing runtime freshness maximum. Outcome data was not used to fit guards; chronologically later validation is required.

## Across-collection measurements

| Metric | Known groups | p25 | Median | p75 | p90 |
|---|---:|---:|---:|---:|---:|
| Observed provider SOLD count | 123 | 3.00 | 5 | 10.50 | 21.00 |
| Distinct SOLD assets | 123 | 3.00 | 5 | 10.00 | 20.80 |
| Hourly median SOLD | 123 | 0.00 | 0 | 0.00 | 1.00 |
| Median inter-sale seconds | 108 | 2675.250 | 7411.5 | 15715.875 | 31439.500 |
| Observed priced volume | 123 | 48.771950 | 106.141330 | 208.1947743700 | 504.8180 |
| Known buyer diversity | 114 | 3.00 | 5 | 9.00 | 17.70 |
| Observed inventory | 22 | 3.25 | 4.5 | 10.25 | 151.70 |
| Offer/ask spread | 5 | -0.01394989051282051282051282051 | 0.07520325203252032520325203252 | 0.09811320754716981132075471698 | 0.1512452830188679245283018868 |
| Median price trend | 62 | -0.1307017544166666666666666666 | 0 | 0.1479671280276816608996539792 | 0.8537433155080213903743315508 |

## Remaining insufficiency

- INSUFFICIENT_CURRENT_DISCOUNT_COHORT: 109 collections.
- ACTIVE_OFFER_CONTEXT_UNKNOWN: 118 collections.
- EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM: 121 collections.
- INSUFFICIENT_DISTINCT_PRICED_NFTS: 27 collections.
- BUYER_DIVERSITY_PARTIALLY_UNKNOWN: 10 collections.

Inventory and offers are fresh observed partial samples, not a complete book. Negative collection-level offer/ask spread is a descriptive aggregation across applicable candidates and domains; it is not an executable arbitrage quote. Candidate-specific scope, attributes, domain, quantity, expiry and fees must all pass separately. Unknown buyers are not assumed distinct. No inferred sale from missing listings.

Earlier incomplete research remains in `docs/evidence/getgems-calibration-initial-2026-10-19.json`; it had zero certified hours and cannot justify guards. Completed evidence: `docs/evidence/getgems-calibration-complete-2026-10-19.json`. Fee/offer live proof: `getgems-fee-offer-context-2026-10-19.md`.
