# Daily analysis and long-term value: offline results

No model API calls were made. Economics uses synthetic token workloads; freshness assumes perfect interpretation of authored state transitions. These results do not establish model quality or customer savings.

## Scheduled analysis costs

Projected October 2026 AI spend, Sonnet 5, standard processing, no cache discount. Includes classification, meetings, project cycles, retry allowance and deferred catch-up. License and infrastructure costs are separate.

| Workload | Every 30 minutes | Evening | Evening + morning | Evening + manual | Evening reduction |
|---|---:|---:|---:|---:|---:|
| small_team | $27.54 | $12.31 | $12.35 | $12.31 | 55.3% |
| design_partner | $95.32 | $58.33 | $60.51 | $59.22 | 38.8% |
| larger_org | $631.63 | $508.34 | $515.60 | $508.34 | 19.5% |

With idealized one-hour cache reuse enabled, the modeled evening savings are smaller:

| Workload | Frequent, cache on | Evening, cache on | Reduction |
|---|---:|---:|---:|
| small_team | $18.35 | $12.39 | 32.5% |
| design_partner | $67.75 | $52.69 | 22.2% |
| larger_org | $427.15 | $377.85 | 11.5% |

Design-partner evening model choices, including unchanged light-model classification and other AI work:

| Main model | Standard, cache off | Batch reasoning only, cache off |
|---|---:|---:|
| sonnet-5 | $58.33 | $48.52 |
| sol-6.1 | $58.33 | $48.52 |
| opus-5.5 | $112.59 | $92.96 |

The 50% batch discount applies only to reasoning in this projection. Batch completion latency is additional and is not included in the freshness table. Output caps, per-audience overlap, cache writes and the unchanged jobs materially affect savings.

## Freshness under perfect interpretation

18 newly authored cases, 15 expected attention-item checkpoints. These cases deliberately stress late, urgent and corrected information; they are not a representative frequency distribution of customer work.

| Cadence | Current expected items | Stale items | Deadline misses | Longest processing delay | Unauthorized items |
|---|---:|---:|---:|---:|---:|
| half_hourly | 15/15 | 0 | 0 | 0.6 hours | 0 |
| evening | 3/15 | 4 | 13 | 66.9 hours | 0 |
| evening_morning | 8/15 | 3 | 9 | 57.9 hours | 0 |
| evening_manual | 11/15 | 2 | 5 | 24.1 hours | 0 |

Free source withdrawals and permission checks are assumed immediate. Manual refreshes are six preselected clicks across the fixture window; they do not prove that a user would notice the need to click. Even evening + morning leaves midday corrections and weekend blockers late.

## Reviewed-history memory scale

Local ephemeral PGlite PostgreSQL-compatible database; three warmed traced reads per size, three years of changes across 12 projects. Each approved change also has a linked decision. All seeded data is rolled back.

| Approved changes | First untraced read | Median traced read | Peak Python allocations | SQL calls/read | Returned JSON |
|---|---:|---:|---:|---:|---:|
| 1,000 | 0.13s | 0.38s | 1.28 MiB | 31 | 154.0 KiB |
| 5,000 | 1.26s | 2.51s | 1.30 MiB | 127 | 154.1 KiB |
| 20,000 | 13.46s | 19.26s | 1.30 MiB | 487 | 154.2 KiB |

Allocation tracing adds overhead; the untraced figure is a first read, not a repeated production latency statistic. Python allocations and returned payload stay roughly bounded while read latency grows faster than row count. The linked-decision plan scans the decision table for each history page. This is a bottleneck candidate to verify on native PostgreSQL before changing indexes or queries. Returned JSON is not an actual model prompt or measured vendor token count.

## Licensing scenarios

Illustrative support/infrastructure costs and organization prices from economics-v1.json. This is contribution after those costs, excluding acquisition, development, taxes and other overhead; it is not company profit or validated willingness to pay.

| Workload | Base license | Included AI budget | Evening contribution margin | Base license for assumed 70% contribution target |
|---|---:|---:|---:|---:|
| small_team | $99 | $15 | 37.1% | $207.71 |
| design_partner | $249 | $50 | 23.5% | $650.69 |
| larger_org | $999 | $200 | 25.0% | $3075.72 |

These price floors depend on the assumed costs and 1.25x AI overage multiplier. They are sensitivity calculations, not recommendations to charge these amounts.

## Pilot report

The synthetic demonstration produces 3 latest person/item reviews across 2 unique items. 1 item has useful feedback, 1 has conflicting feedback, and 1 review lacks time.

Real pilot results were not collected. Unit cost and all-in cost are withheld in the demonstration because coverage and infrastructure/support costs are unknown. Evidence-attested completed actions require completion and verification timestamps plus a source ID; user-reported 'helped' never counts as an externally verified action.

## Recommended next decisions

1. Test evening + morning as the economical default; retain source sync and free permission/withdrawal checks during the day.
2. Display analysis time and pending new evidence. Offer estimated-cost manual refreshes, with a separate option for business-hours freshness where needed.
3. Select a stronger model only after matched real-model quality/cost evaluation; the offline oracle cannot rank providers.
4. Validate the linked-decision lookup on native PostgreSQL and a realistic permission distribution before production optimization.
5. Collect complete matched pilot cohorts and actual vendor cost/support effort before setting licenses or claiming savings.

Frozen suite SHA-256: `710b1a52e523f98595361cf0fc731d78643e2365441ffc26e6f5d329c4f15a26`.
