"""Generates the calibration report a human reviews before actually setting rubric threshold
values via agent_config.set_config -- this pipeline never calls set_config itself. Computed over
the FINAL SAMPLED fixture (what a human is about to review and what ships as the versioned test
fixture), not the full processed population.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from calibration_pipeline.sample import compute_dependency_depth, compute_techdebt_density


def _parse_dt(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


@dataclass
class CalibrationStats:
    n: int
    reopen_rate_pct: float
    reopened_count_median: float
    reopened_count_p90: float
    dependency_depth_median: float
    dependency_depth_p90: float
    techdebt_density_median: float
    techdebt_density_p90: float
    techdebt_issue_pct: float
    resolved_pct: float
    cycle_time_days_median: float | None
    label_frequency: dict[str, int]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * pct
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return ordered[f]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def compute_calibration_stats(fixture: list[dict], techdebt_phrases: list[str] | None = None) -> CalibrationStats:
    phrases = techdebt_phrases or []
    n = len(fixture)
    by_id = {i["issue_id"]: i for i in fixture}

    reopen_counts = [i.get("reopened_count", 0) for i in fixture]
    depths = [compute_dependency_depth(i, by_id) for i in fixture]
    densities = [compute_techdebt_density(i, phrases) for i in fixture]

    reopened_n = sum(1 for c in reopen_counts if c > 0)
    techdebt_n = sum(1 for d in densities if d > 0)

    resolved = [i for i in fixture if i.get("resolved_at")]
    cycle_times = []
    for i in resolved:
        created = _parse_dt(i.get("created_at"))
        resolved_at = _parse_dt(i.get("resolved_at"))
        if created and resolved_at:
            cycle_times.append((resolved_at - created).total_seconds() / 86400)

    label_frequency: dict[str, int] = {}
    for i in fixture:
        for label in i.get("labels", []):
            label_frequency[label] = label_frequency.get(label, 0) + 1

    return CalibrationStats(
        n=n,
        reopen_rate_pct=(reopened_n / n * 100) if n else 0.0,
        reopened_count_median=statistics.median(reopen_counts) if reopen_counts else 0.0,
        reopened_count_p90=_percentile(reopen_counts, 0.9),
        dependency_depth_median=statistics.median(depths) if depths else 0.0,
        dependency_depth_p90=_percentile(depths, 0.9),
        techdebt_density_median=statistics.median(densities) if densities else 0.0,
        techdebt_density_p90=_percentile(densities, 0.9),
        techdebt_issue_pct=(techdebt_n / n * 100) if n else 0.0,
        resolved_pct=(len(resolved) / n * 100) if n else 0.0,
        cycle_time_days_median=statistics.median(cycle_times) if cycle_times else None,
        label_frequency=dict(sorted(label_frequency.items(), key=lambda kv: (-kv[1], kv[0]))),
    )


def render_calibration_report_markdown(
    source_name: str, stats: CalibrationStats, generated_at: datetime,
    data_limitations: list[str] | None = None,
) -> str:
    cycle_time_line = (
        f"{stats.cycle_time_days_median:.1f} days" if stats.cycle_time_days_median is not None else "n/a (no resolved issues in sample)"
    )
    label_lines = "\n".join(f"- `{label}`: {count}" for label, count in stats.label_frequency.items()) or "(none)"

    limitations_block = ""
    if data_limitations:
        items = "\n".join(f"- {note}" for note in data_limitations)
        limitations_block = f"""
## ⚠ Data limitations for this source
The sections below marked accordingly reflect what this specific source's raw data actually
contains -- a 0%/0 value in a limited section means "not tracked in this data," NOT "confirmed
zero occurrences." Read those numbers as absent, not as a finding.

{items}
"""

    return f"""# Calibration Report — {source_name}

Generated: {generated_at.isoformat()}
Sample size: {stats.n} issue(s)

**This report informs rubric threshold values — it does not set them.** A person reviews these
numbers and decides what, if anything, to change via `agent_config.set_config`.
{limitations_block}
## Reopen rate
- Issues reopened at least once: {stats.reopen_rate_pct:.1f}%
- Median reopened_count: {stats.reopened_count_median:.1f}
- 90th percentile reopened_count: {stats.reopened_count_p90:.1f}

## Dependency chain depth
- Median depth: {stats.dependency_depth_median:.1f}
- 90th percentile depth: {stats.dependency_depth_p90:.1f}

## Technical-debt language density
- Issues with any tech-debt language: {stats.techdebt_issue_pct:.1f}%
- Median density (hits per comment): {stats.techdebt_density_median:.3f}
- 90th percentile density: {stats.techdebt_density_p90:.3f}

## Cycle time
- Resolved: {stats.resolved_pct:.1f}%
- Median cycle time: {cycle_time_line}

## Labels observed
{label_lines}

## Human sign-off
- [ ] Reviewed by: ______________________  Date: ______________
- [ ] Rubric thresholds updated via `agent_config.set_config` (which agent/config_key/values): ______________________
- [ ] No change warranted this cycle
"""


def write_calibration_report(
    path: Path, source_name: str, fixture: list[dict], techdebt_phrases: list[str] | None = None,
    data_limitations: list[str] | None = None,
) -> Path:
    stats = compute_calibration_stats(fixture, techdebt_phrases)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_calibration_report_markdown(source_name, stats, datetime.now(), data_limitations),
        encoding="utf-8",
    )
    return path
