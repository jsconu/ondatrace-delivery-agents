"""Manual driver for the calibration pipeline. No LLM, no database -- this pipeline never imports
pmo_agents.db, per doc 08's own "no raw source data in or accessible from the production database"
acceptance criterion.

Usage:
    python -m calibration_pipeline.cli fetch --source fake_source
    python -m calibration_pipeline.cli gate --source fake_source
    python -m calibration_pipeline.cli normalize --source fake_source
    python -m calibration_pipeline.cli redact --source fake_source
    python -m calibration_pipeline.cli sample --source fake_source --target-size 20
    python -m calibration_pipeline.cli report --source fake_source
    python -m calibration_pipeline.cli run-all --source fake_source --target-size 20
    python -m calibration_pipeline.cli discover-sources --max-results 5

`discover-sources` is intended to be triggered weekly by the OS's own scheduler (Windows Task
Scheduler / cron) -- see README.md's Calibration pipeline section for the exact commands. It only
logs candidate leads to a local JSON file; it never writes to manifest.py or fetches a candidate's
actual data content (see calibration_pipeline/discovery.py's module docstring for why).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from calibration_pipeline import candidates, license_gate
from calibration_pipeline.discovery import DEFAULT_KEYWORDS, discover_all
from calibration_pipeline.manifest import get_source
from calibration_pipeline.normalize import normalize_source
from calibration_pipeline.pipeline import run_pipeline
from calibration_pipeline.raw_loaders import load_raw
from calibration_pipeline.redact import redact_fixture
from calibration_pipeline.report import write_calibration_report
from calibration_pipeline.sample import sample_fixture
from calibration_pipeline.sources.registry import get_fetcher
from pmo_agents.observability import init_sentry

DEFAULT_RAW_DIR = Path("data/public-calibration/raw")
DEFAULT_PROCESSED_DIR = Path("data/public-calibration/processed")
DEFAULT_FIXTURE_DIR = Path("tests/fixtures/calibration")
DEFAULT_REPORT_DIR = Path("calibration_pipeline/reports")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("fetch", "gate", "normalize", "redact", "report"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--source", required=True)
        sub.add_argument("--raw-dir", default=str(DEFAULT_RAW_DIR))
        sub.add_argument("--processed-dir", default=str(DEFAULT_PROCESSED_DIR))
        sub.add_argument("--fixture-dir", default=str(DEFAULT_FIXTURE_DIR))
        sub.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))

    sample_parser = subparsers.add_parser("sample")
    sample_parser.add_argument("--source", required=True)
    sample_parser.add_argument("--processed-dir", default=str(DEFAULT_PROCESSED_DIR))
    sample_parser.add_argument("--fixture-dir", default=str(DEFAULT_FIXTURE_DIR))
    sample_parser.add_argument("--target-size", type=int, default=100)

    run_all_parser = subparsers.add_parser("run-all")
    run_all_parser.add_argument("--source", required=True)
    run_all_parser.add_argument("--raw-dir", default=str(DEFAULT_RAW_DIR))
    run_all_parser.add_argument("--processed-dir", default=str(DEFAULT_PROCESSED_DIR))
    run_all_parser.add_argument("--fixture-dir", default=str(DEFAULT_FIXTURE_DIR))
    run_all_parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    run_all_parser.add_argument("--target-size", type=int, default=100)

    discover_parser = subparsers.add_parser("discover-sources")
    discover_parser.add_argument("--keywords", default=None, help="comma-separated; default: built-in PM keyword list")
    discover_parser.add_argument("--max-results", type=int, default=10)
    discover_parser.add_argument("--candidates-file", default=str(candidates.CANDIDATES_PATH))

    args = parser.parse_args()

    if args.command == "discover-sources":
        keywords = args.keywords.split(",") if args.keywords else DEFAULT_KEYWORDS
        run_result = discover_all(keywords=keywords, max_results=args.max_results)
        candidates_file = Path(args.candidates_file)
        existing = candidates.load_candidates(candidates_file)
        merged, new_count = candidates.merge_new_candidates(existing, run_result.candidates)
        candidates.save_candidates(merged, candidates_file)
        result = {
            "queried_keywords": run_result.queried_keywords,
            "candidates_found_this_run": len(run_result.candidates),
            "new_candidates": new_count,
            "total_candidates_tracked": len(merged),
            "errors": run_result.errors,
            "candidates_file": str(candidates_file),
        }
        print(json.dumps(result, indent=2, default=str))
        return

    spec = get_source(args.source)

    if args.command == "fetch":
        license_gate.check_fetchable(spec)
        fetcher = get_fetcher(spec)
        fetch_result = fetcher.fetch(Path(args.raw_dir) / spec.name)
        result = {
            "source_name": fetch_result.source_name, "raw_dir": str(fetch_result.raw_dir),
            "record_count": fetch_result.record_count, "fetched_at": fetch_result.fetched_at,
        }
    elif args.command == "gate":
        license_gate.check_fetchable(spec)
        license_gate.check_promotable(spec)
        result = {"source_name": spec.name, "license_status": spec.license_status, "gate": "passed"}
    elif args.command == "normalize":
        raw_issues = load_raw(spec.name, Path(args.raw_dir) / spec.name)
        normalized = normalize_source(spec.name, raw_issues)
        result = {"normalized_count": len(normalized)}
    elif args.command == "redact":
        raw_issues = load_raw(spec.name, Path(args.raw_dir) / spec.name)
        normalized = normalize_source(spec.name, raw_issues)
        redacted = redact_fixture(spec.name, normalized)
        out_dir = Path(args.processed_dir) / spec.name
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "redacted.json").write_text(json.dumps(redacted, indent=2, default=str), encoding="utf-8")
        result = {"redacted_count": len(redacted), "path": str(out_dir / "redacted.json")}
    elif args.command == "sample":
        redacted = json.loads((Path(args.processed_dir) / spec.name / "redacted.json").read_text(encoding="utf-8"))
        sample = sample_fixture(redacted, args.target_size)
        fixture_dir = Path(args.fixture_dir)
        fixture_dir.mkdir(parents=True, exist_ok=True)
        fixture_path = fixture_dir / f"{spec.name}.json"
        fixture_path.write_text(json.dumps(sample, indent=2, default=str), encoding="utf-8")
        result = {"sample_count": len(sample), "path": str(fixture_path)}
    elif args.command == "report":
        fixture = json.loads((Path(args.fixture_dir) / f"{spec.name}.json").read_text(encoding="utf-8"))
        report_path = write_calibration_report(
            Path(args.report_dir) / f"{spec.name}_calibration_report.md", spec.name, fixture,
            data_limitations=spec.extra.get("data_limitations"),
        )
        result = {"report_path": str(report_path)}
    elif args.command == "run-all":
        pipeline_result = run_pipeline(
            spec.name, Path(args.raw_dir), Path(args.processed_dir), Path(args.fixture_dir),
            Path(args.report_dir), target_sample_size=args.target_size,
        )
        result = {
            "source_name": pipeline_result.source_name,
            "processed_count": pipeline_result.processed_count,
            "fixture_count": pipeline_result.fixture_count,
            "fixture_path": str(pipeline_result.fixture_path),
            "report_path": str(pipeline_result.report_path),
        }

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:calibration_pipeline")
    main()
