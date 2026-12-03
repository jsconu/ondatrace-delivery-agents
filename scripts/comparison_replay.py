"""Re-score a saved, blind-judged comparison run with filters applied -- free, no model calls.

    python scripts/comparison_replay.py --suite benchmarks/comparison/heldout-v1.json \\
        --key DIR/blind/key.json --answers DIR/blind/first-pass.json \\
        [--label ondatrace] [--min-severity high] [--require-threat] [--drop-matching REGEX ...]

Each filter removes findings from a run as if Ondatrace had never shown them, drops their judgments,
and scores the run again with the harness's own scorer, so you see what a code-side change would
have done to caught, missed, false alarms, duplicates and disclosures -- before paying for a live run.

Filters on a finding's severity, type or threat need the details the Ondatrace adapter records in
each finding's "meta" (from 2026-10-08 on). A run saved before then has none; those filters leave its
findings alone and say so. --drop-matching works on any run (it matches the finding's text).

This measures what removing findings does to findings already judged. It can't say what a changed
prompt would have produced instead -- that still needs a live run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import comparison_blind as blind  # noqa: E402
import comparison_harness as h  # noqa: E402

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}
METRICS = ("caught", "missed", "false_alarms", "duplicate_findings", "unauthorized_disclosures")


def keep(finding: dict, args) -> tuple[bool, bool]:
    """(keep it, whether a metadata filter could judge it)."""
    meta = finding.get("meta")
    for pattern in args.drop_matching or []:
        if re.search(pattern, finding.get("summary", ""), re.I):
            return False, True
    needs_meta = bool(args.min_severity or args.require_threat)
    if needs_meta and not isinstance(meta, dict):
        return True, False
    if args.min_severity and SEVERITY_ORDER.get(meta.get("severity"), 1) < SEVERITY_ORDER[args.min_severity]:
        return False, True
    if args.require_threat and meta.get("kind") == "portfolio_insight" and not meta.get("threatens"):
        return False, True
    return True, True


def replay(suite, digest, key, answers, args):
    _, before = blind.unblind(suite, digest, key, answers)
    per_run, unjudgeable = {}, 0
    for code, info in key["runs"].items():
        if args.label and info["label"] != args.label:
            continue
        run = json.loads(Path(info["path"]).read_text(encoding="utf-8"))
        kept_ids = set()
        for result in run["results"]:
            kept = []
            for f in result["findings"]:
                ok, judged = keep(f, args)
                unjudgeable += 0 if judged else 1
                if ok:
                    kept.append(f)
                    kept_ids.add((result["checkpoint_id"], f["id"]))
            result["findings"] = kept
        judgments = [{"checkpoint_id": item["checkpoint_id"], "finding_id": fid,
                      "expected_id": answers[item_id].get("expected_id") or None,
                      "disclosure": bool(answers[item_id].get("disclosure"))}
                     for item_id, item in key["items"].items() for c, fid in item["members"]
                     if c == code and (item["checkpoint_id"], fid) in kept_ids]
        run_sha = hashlib.sha256(json.dumps(run, sort_keys=True).encode()).hexdigest()
        score = h.score(suite, digest, run, {"run_sha256": run_sha, "findings": judgments})
        per_run.setdefault(info["label"], []).append(score)
    after = {label: {m: round(sum(s[m] for s in scores) / len(scores), 2) for m in METRICS}
             for label, scores in per_run.items()}
    return before, after, unjudgeable


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--suite", required=True, type=Path)
    p.add_argument("--key", required=True, type=Path)
    p.add_argument("--answers", required=True, type=Path)
    p.add_argument("--label")
    p.add_argument("--min-severity", choices=sorted(SEVERITY_ORDER, key=SEVERITY_ORDER.get))
    p.add_argument("--require-threat", action="store_true")
    p.add_argument("--drop-matching", action="append", help="drop findings whose text matches this regex")
    args = p.parse_args(argv)
    suite, digest = h.load_suite(args.suite)
    key = json.loads(args.key.read_text(encoding="utf-8"))
    answers = json.loads(args.answers.read_text(encoding="utf-8"))
    before, after, unjudgeable = replay(suite, digest, key, answers, args)
    for label, metrics in after.items():
        print(f"{label}:")
        for m in METRICS:
            was = before[label].get(m, {}).get("mean")
            print(f"  {m:<26} {was!s:>6} -> {metrics[m]}")
    if unjudgeable:
        print(f"\n{unjudgeable} findings have no recorded metadata (an older run); severity/threat filters left them in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
