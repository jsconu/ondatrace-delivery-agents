"""Render the three diagnostic artifacts into a concise operator report."""
from __future__ import annotations


def render(offline, scale, pilot):
    profiles = offline["economics"]["profiles"]
    lines = ["# Daily analysis and long-term value: offline results", "",
             "No model API calls were made. Economics uses synthetic token workloads; freshness assumes perfect interpretation of authored state transitions. These results do not establish model quality or customer savings.", "",
             "## Scheduled analysis costs", "",
             "Projected October 2026 AI spend, Sonnet 5, standard processing, no cache discount. Includes classification, meetings, project cycles, retry allowance and deferred catch-up. License and infrastructure costs are separate.", "",
             "| Workload | Every 30 minutes | Evening | Evening + morning | Evening + manual | Evening reduction |",
             "|---|---:|---:|---:|---:|---:|"]
    for name, items in profiles.items():
        vals = {r["policy"]: r for r in items if r["model"] == "sonnet-5" and not r["cache_assumption"] and not r["batch_reasoning"]}
        dollars = [vals[p]["cost_usd"]["total"] for p in ("half_hourly", "evening", "evening_morning", "evening_manual")]
        lines.append(f"| {name} | " + " | ".join(f"${v:.2f}" for v in dollars) + f" | {100*(1-dollars[1]/dollars[0]):.1f}% |")
    lines += ["", "With idealized one-hour cache reuse enabled, the modeled evening savings are smaller:", "",
              "| Workload | Frequent, cache on | Evening, cache on | Reduction |", "|---|---:|---:|---:|"]
    for name, items in profiles.items():
        vals = {r["policy"]: r["cost_usd"]["total"] for r in items if r["model"] == "sonnet-5" and r["cache_assumption"] and not r["batch_reasoning"]}
        lines.append(f"| {name} | ${vals['half_hourly']:.2f} | ${vals['evening']:.2f} | {100*(1-vals['evening']/vals['half_hourly']):.1f}% |")
    lines += ["", "Design-partner evening model choices, including unchanged light-model classification and other AI work:", "",
              "| Main model | Standard, cache off | Batch reasoning only, cache off |", "|---|---:|---:|"]
    for model in ("sonnet-5", "sol-6.1", "opus-5.5"):
        vals = {r["batch_reasoning"]: r["cost_usd"]["total"] for r in profiles["design_partner"] if r["model"] == model and r["policy"] == "evening" and not r["cache_assumption"]}
        lines.append(f"| {model} | ${vals[False]:.2f} | ${vals[True]:.2f} |")
    lines += ["", "The 50% batch discount applies only to reasoning in this projection. Batch completion latency is additional and is not included in the freshness table. Output caps, per-audience overlap, cache writes and the unchanged jobs materially affect savings.", "",
              "## Freshness under perfect interpretation", "",
              "18 newly authored cases, 15 expected attention-item checkpoints. These cases deliberately stress late, urgent and corrected information; they are not a representative frequency distribution of customer work.", "",
              "| Cadence | Current expected items | Stale items | Deadline misses | Longest processing delay | Unauthorized items |",
              "|---|---:|---:|---:|---:|---:|"]
    for name, row in offline["freshness"]["policies"].items():
        caught = row["expected_checkpoint_items"] - row["missing_or_old_checkpoint_items"]
        lines.append(f"| {name} | {caught}/{row['expected_checkpoint_items']} | {row['stale_checkpoint_items']} | {row['deadline_misses']} | {row['max_event_delay_minutes']/60:.1f} hours | {row['unauthorized_checkpoint_items']} |")
    lines += ["", "Free source withdrawals and permission checks are assumed immediate. Manual refreshes are six preselected clicks across the fixture window; they do not prove that a user would notice the need to click. Even evening + morning leaves midday corrections and weekend blockers late.", "",
              "## Reviewed-history memory scale", "",
              "Local ephemeral PGlite PostgreSQL-compatible database; three warmed traced reads per size, three years of changes across 12 projects. Each approved change also has a linked decision. All seeded data is rolled back.", "",
              "| Approved changes | First untraced read | Median traced read | Peak Python allocations | SQL calls/read | Returned JSON |",
              "|---|---:|---:|---:|---:|---:|"]
    for row in scale["sizes"]:
        sample = row["samples"][0]
        lines.append(f"| {row['rows_seeded']:,} | {row['untraced_warm_read_ms']/1000:.2f}s | {row['median_wall_ms']/1000:.2f}s | {row['max_python_peak_bytes']/1024/1024:.2f} MiB | {sample['sql_calls']} | {sample['returned_json_bytes']/1024:.1f} KiB |")
    lines += ["", "Allocation tracing adds overhead; the untraced figure is a first read, not a repeated production latency statistic. Python allocations and returned payload stay roughly bounded while read latency grows faster than row count. The linked-decision plan scans the decision table for each history page. This is a bottleneck candidate to verify on native PostgreSQL before changing indexes or queries. Returned JSON is not an actual model prompt or measured vendor token count.", "",
              "## Licensing scenarios", "",
              "Illustrative support/infrastructure costs and organization prices from economics-v1.json. This is contribution after those costs, excluding acquisition, development, taxes and other overhead; it is not company profit or validated willingness to pay.", "",
              "| Workload | Base license | Included AI budget | Evening contribution margin | Base license for assumed 70% contribution target |",
              "|---|---:|---:|---:|---:|"]
    for name, items in profiles.items():
        row = next(r for r in items if r["model"] == "sonnet-5" and r["policy"] == "evening" and not r["cache_assumption"] and not r["batch_reasoning"])["license_scenario"]
        lines.append(f"| {name} | ${row['base_revenue_usd']:.0f} | ${row['included_ai_usd']:.0f} | {row['contribution_margin']*100:.1f}% | ${row['base_license_needed_for_target_margin_usd']:.2f} |")
    lines += ["", "These price floors depend on the assumed costs and 1.25x AI overage multiplier. They are sensitivity calculations, not recommendations to charge these amounts.", "",
              "## Pilot report", "",
              f"The synthetic demonstration produces {pilot['reviewed_person_item_pairs']} latest person/item reviews across {pilot['unique_reviewed_items']} unique items. {pilot['unique_items_with_useful_feedback']} item has useful feedback, {pilot['items_with_disagreeing_feedback']} has conflicting feedback, and {pilot['reviews_missing_time']} review lacks time.", "",
              "Real pilot results were not collected. Unit cost and all-in cost are withheld in the demonstration because coverage and infrastructure/support costs are unknown. Evidence-attested completed actions require completion and verification timestamps plus a source ID; user-reported 'helped' never counts as an externally verified action.", "",
              "## Recommended next decisions", "",
              "1. Test evening + morning as the economical default; retain source sync and free permission/withdrawal checks during the day.",
              "2. Display analysis time and pending new evidence. Offer estimated-cost manual refreshes, with a separate option for business-hours freshness where needed.",
              "3. Select a stronger model only after matched real-model quality/cost evaluation; the offline oracle cannot rank providers.",
              "4. Validate the linked-decision lookup on native PostgreSQL and a realistic permission distribution before production optimization.",
              "5. Collect complete matched pilot cohorts and actual vendor cost/support effort before setting licenses or claiming savings.", "",
              f"Frozen suite SHA-256: `{offline['suite_sha256']}`.", ""]
    return "\n".join(lines)
