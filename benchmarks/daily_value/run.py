"""Offline tools: python -m benchmarks.daily_value.run --help.

Default path reads fixtures only. Scale is opt-in and guarded to local databases.
Pilot DB export is explicit, read-only, operator-scoped; no vendor model clients.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

from . import cadence, economics, pilot, scoring

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("offline", "score", "packets", "scale", "pilot", "pilot-db", "report"))
    parser.add_argument("--suite", type=Path, default=HERE / "suite-v1.json")
    parser.add_argument("--config", type=Path, default=HERE / "economics-v1.json")
    parser.add_argument("--input", type=Path, help="Predictions, timestamped token trace, or pilot export")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--processing-minutes", type=float, default=5)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000, 20000])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--org-id", type=UUID)
    parser.add_argument("--start", help="Inclusive whole UTC-day boundary for pilot-db")
    parser.add_argument("--end", help="Exclusive whole UTC-day boundary for pilot-db")
    args = parser.parse_args()
    if args.command == "report":
        from .report import render
        directory = args.input or HERE / "results"
        payload = [json.loads((directory / name).read_text()) for name in
                   ("offline-v1.json", "memory-scale-v1.json", "pilot-example-report-v1.json")]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(render(*payload))
        print(json.dumps({"out": str(args.out), "kind": "operator report", "model_api_calls": 0}))
        return
    if args.command == "scale":
        from .scale import matrix
        result = matrix(args.sizes, args.years, args.repeat)
    elif args.command in {"pilot", "pilot-db"}:
        if args.command == "pilot-db":
            if not all((args.org_id, args.start, args.end)):
                parser.error("pilot-db requires --org-id, --start and --end")
            from pmo_agents.db import get_conn
            with get_conn() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                data = pilot.export_db(conn, str(args.org_id), cadence.instant(args.start), cadence.instant(args.end))
        else:
            data = json.loads((args.input or HERE / "pilot-example-v1.json").read_text())
        result = pilot.report(data)
    else:
        suite, fingerprint = scoring.load_suite(args.suite)
        if args.command == "packets":
            result = scoring.blind_packets(suite)
        elif args.command == "score":
            if args.input is None:
                parser.error("score requires --input")
            result = scoring.score(suite, json.loads(args.input.read_text()))
        else:
            fresh = cadence.freshness(suite, args.processing_minutes)
            # Score even the ideal-understanding replay with the independent
            # required-source answer key; no special allowance for unsafe output.
            scores = {name: scoring.score(suite, {c["case"]: c["predictions"] for c in value["cases"]})
                      for name, value in fresh["policies"].items()}
            config = json.loads(args.config.read_text())
            trace = json.loads(args.input.read_text()) if args.input else None
            result = {"suite_sha256": fingerprint, "freshness": fresh, "structured_scores": scores,
                      "economics": economics.evaluate(config, trace), "model_api_calls": 0}
        result["suite_sha256"] = fingerprint
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, default=str, allow_nan=False) + "\n")
    print(json.dumps({"out": str(args.out), "kind": result.get("kind", args.command), "model_api_calls": 0}))


if __name__ == "__main__":
    main()
