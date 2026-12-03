"""Read background or saved comparison usage by stage. No model calls, no source text in output."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def saved_usage(path: Path) -> dict:
    """Combine checkpoint meter snapshots; legacy rows cannot recover a stage breakdown."""
    totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_searches": 0, "by_stage": {}}
    missing = 0
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        usage = row.get("llm_usage")
        if usage is None:
            missing += 1
            continue
        stages = usage.get("by_stage", {"unattributed": usage})
        for key in ("calls", "input_tokens", "output_tokens", "web_searches"):
            expected = usage.get(key, 0)
            if sum(counts.get(key, 0) for counts in stages.values()) != expected:
                raise ValueError("Stage usage does not reconcile with the checkpoint total.")
            totals[key] += expected
        for name, counts in stages.items():
            target = totals["by_stage"].setdefault(name, {})
            for key in ("calls", "input_tokens", "output_tokens", "web_searches", "cache_read_tokens", "cache_write_tokens"):
                target[key] = target.get(key, 0) + (counts.get(key) or 0)
            for key in ("failed_calls", "elapsed_ms"):
                if key not in target:
                    target[key] = counts.get(key)
                elif target[key] is None or counts.get(key) is None:
                    target[key] = None
                else:
                    target[key] += counts[key]
        for name, counts in (usage.get("by_model") or {}).items():
            target = totals.setdefault("by_model", {}).setdefault(name, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            for key in target:
                target[key] += counts.get(key) or 0
    return {"usage": totals, "checkpoints_without_usage": missing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--results", type=Path, help="Saved comparison checkpoint JSONL")
    source.add_argument("--org-id", type=UUID, help="Read-only background-job report for this organization")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    from pmo_agents.llm_usage import background_usage_by_stage, cost_by_stage, estimated_cost_usd
    if args.results:
        report = saved_usage(args.results)
        # Answered calls only, so models may sum to less than the stages (failed calls have no model).
        report["models"] = {name: {**counts, "cost_usd": round(estimated_cost_usd(counts["input_tokens"], counts["output_tokens"]), 6)}
                            for name, counts in sorted(report["usage"].pop("by_model", {}).items())}
        report["stages"] = cost_by_stage(report.pop("usage"))
        report["scope"] = "saved checkpoint model usage"
    else:
        from pmo_agents.db import get_conn
        with get_conn() as conn:
            stages = background_usage_by_stage(conn, str(args.org_id), args.days)
        report = {"scope": "background jobs only; website usage excluded", "stages": stages}
    report["estimated_cost_usd"] = sum(row["cost_usd"] for row in report["stages"])
    report["notes"] = [
        "Costs use currently configured rates and standard-model-equivalent tokens; they are not invoices.",
        "Failed attempts count as calls; their token usage and charges may be unknown.",
        "Elapsed time sums API-call duration, including overlaps; it is not end-to-end wall time.",
        "Provider SDK retries inside a send are not separately counted.",
    ]
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
