"""Paired local history reads: duplicate source-resolution control versus single resolution.

Same seeded history, viewer and clock; compare full reports and count actual SELECT work. No model
calls. The scratch transaction is always rolled back. Timings are diagnostics, not an SLA.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from benchmarks.daily_value.scale import MeasuredConnection, seed
from pmo_agents.portfolio_intelligence import evidence_chain, longitudinal_memory as memory
from scripts import longitudinal_memory_scale as existing


def duplicate_resolution(conn, org_id, items):
    """The previous _readers implementation, kept solely as the measured control."""
    readers = evidence_chain.item_readers(conn, org_id, items)
    for item, links in evidence_chain.source_links(conn, org_id, items).items():
        if any(link.ref.get("task_source_id") for link in links):
            readers[item] = frozenset()
    return readers


def run(*, sizes=(1000, 5000, 20000), repeat=2, years=3):
    if not sizes or any(type(n) is not int or n < 100 for n in sizes) or type(repeat) is not int or repeat < 1:
        raise ValueError("Sizes must be at least 100 records, and repeats at least one.")
    if type(years) is not int or years < 1:
        raise ValueError("Years must be at least one.")
    current = memory._readers
    results = []
    try:
        for count in sizes:
            conn = existing._connect()  # existing mandatory local-only guard
            conn.prepare_threshold = None
            try:
                org, viewer = seed(conn, count, years)
                clock = datetime.now(timezone.utc)
                measured = MeasuredConnection(conn)
                outputs, samples = {}, {"duplicate_resolution": [], "single_resolution": []}

                def read(label, reader):
                    memory._readers = reader
                    measured.reset()
                    started = time.perf_counter()
                    report = memory.build_memory(measured, org, viewer, as_of=clock)
                    elapsed = (time.perf_counter() - started) * 1000
                    payload = json.dumps(report, default=str, sort_keys=True).encode()
                    digest = hashlib.sha256(payload).hexdigest()
                    if outputs and digest != next(iter(outputs.values())):
                        raise AssertionError("The full memory report changed between paired reads.")
                    outputs[label] = digest
                    return {"wall_ms": round(elapsed, 3), "sql_calls": measured.calls,
                            "rows_fetched": measured.rows, "sql_execute_ms": round(measured.execute_ms, 3),
                            "approval_count": report["approval_count"], "output_sha256": digest}

                read("duplicate_resolution", duplicate_resolution)  # warm both variants
                read("single_resolution", current)
                for index in range(repeat):
                    order = [("duplicate_resolution", duplicate_resolution), ("single_resolution", current)]
                    if index % 2:
                        order.reverse()
                    for label, reader in order:
                        samples[label].append(read(label, reader))
                medians = {name: statistics.median(row["wall_ms"] for row in rows)
                           for name, rows in samples.items()}
                before, after = samples["duplicate_resolution"][0], samples["single_resolution"][0]
                result = {"records": count, "years": years, "samples": samples, "median_wall_ms": medians,
                          "outputs_identical": len(set(outputs.values())) == 1,
                          "sql_calls_removed": before["sql_calls"] - after["sql_calls"],
                          "rows_not_refetched": before["rows_fetched"] - after["rows_fetched"],
                          "latency_reduction_percent": round(100 * (1 - medians["single_resolution"] /
                                                                      medians["duplicate_resolution"]), 2)}
                results.append(result)
                print(f"{count} records: {result['sql_calls_removed']} queries removed; "
                      f"{result['latency_reduction_percent']}% local latency reduction", file=sys.stderr, flush=True)
            finally:
                conn.rollback()
                conn.close()
    finally:
        memory._readers = current
    sources = ["src/pmo_agents/portfolio_intelligence/evidence_chain.py",
               "src/pmo_agents/portfolio_intelligence/longitudinal_memory.py"]
    return {"kind": "paired-memory-source-resolution", "model_api_calls": 0, "results": results,
            "reader_source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in sources},
            "limitations": [
                "Same local synthetic history and frozen clock, warmed reads, alternating variant order.",
                "Baseline restores duplicate source resolution; all other reader behavior is held constant.",
                "Two repetitions per variant by default; timings are descriptive, not statistical or production guarantees.",
                "Counts cover actual fetched rows and statements; they are not invoice or infrastructure savings.",
                "Both variants still traverse the entire approved history; the linked-decision scaling bottleneck remains.",
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000, 20000])
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = run(sizes=args.sizes, repeat=args.repeat, years=args.years)
    rendered = json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
