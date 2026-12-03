"""Check the record-keeping filter against saved, judged comparison runs -- free, no model calls.

    python scripts/record_keeping_check.py

For every saved run with first-pass judgments, counts how many judged findings the filter in
portfolio_reasoning._record_keeping would have held back, split into findings a judge matched to an expected catch
(must be 0) and unmatched ones (false alarms). Saved findings are one "summary" string, so the whole text is checked.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pmo_agents.portfolio_reasoning import _record_keeping  # noqa: E402


def main() -> int:
    lost = 0
    for judged in sorted((ROOT / "benchmarks/comparison/results").glob("*/*/first-pass-scores/*-judgments.json")):
        run = judged.parents[1] / judged.name.replace("-judgments", "")
        if not run.exists():
            continue
        text = {f["id"]: f.get("summary", "") for c in json.loads(run.read_text(encoding="utf-8"))["results"]
                for f in c.get("findings", [])}
        rows = json.loads(judged.read_text(encoding="utf-8"))["findings"]
        held = [r for r in rows if _record_keeping(text.get(r["finding_id"], ""))]
        caught = [r for r in held if r["expected_id"]]
        lost += len(caught)
        print(f"{judged.relative_to(ROOT / 'benchmarks/comparison/results')}: judged {len(rows)}, "
              f"held back {len(held)} ({len(held) - len(caught)} false alarms, {len(caught)} expected catches)")
        for r in caught:
            print("   WOULD LOSE:", text[r["finding_id"]][:200].encode("ascii", "replace").decode())
    return 1 if lost else 0


if __name__ == "__main__":
    raise SystemExit(main())
