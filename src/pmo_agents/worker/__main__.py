"""Entry point for the background worker.

Usage:
    python -m pmo_agents.worker --loop [--tick-interval 60]   # a long-lived service
    python -m pmo_agents.worker --once                        # one tick, then exit (platform cron)
    python -m pmo_agents.worker --dry-run                     # show what a tick would run; run nothing

--loop ticks every --tick-interval seconds until it receives SIGTERM/SIGINT, finishing the tick in
progress first. Every tick is wrapped in a Sentry Crons check-in ("worker-tick"), so Sentry alerts
if the worker stops ticking or a tick hangs -- the one failure the worker cannot report itself.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from typing import Any

import sentry_sdk
from sentry_sdk.crons import monitor

from pmo_agents.config import settings
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.worker.jobs import build_catalog, default_context
from pmo_agents.worker.runner import JobSpec, RunOutcome, tick
from pmo_agents.worker.log_config import configure_logging

log = logging.getLogger("pmo_agents.worker")

# A tick that runs longer than this is reported to Sentry as a timeout (minutes).
_MAX_TICK_RUNTIME_MINUTES = 30


def _monitored_tick(catalog: list[JobSpec], ctx: Any, tick_interval: int) -> list[RunOutcome]:
    monitor_config = {
        "schedule": {"type": "interval", "value": max(1, tick_interval // 60), "unit": "minute"},
        "checkin_margin": 5,
        "max_runtime": _MAX_TICK_RUNTIME_MINUTES,
        "timezone": "UTC",
    }
    with monitor(monitor_slug="worker-tick", monitor_config=monitor_config):
        return tick(catalog, ctx)


def _schema_ready() -> bool:
    """False when the job_runs table is missing, i.e. migration 051 has not been applied yet."""
    with get_conn() as conn:
        return conn.execute("SELECT to_regclass('job_runs') IS NOT NULL AS ready").fetchone()["ready"]


def _summarize(outcomes: list[RunOutcome]) -> str:
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
    return ", ".join(f"{status}={n}" for status, n in sorted(counts.items())) or "nothing to do"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pmo_agents.worker")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loop", action="store_true", help="tick repeatedly until stopped")
    mode.add_argument("--once", action="store_true", help="run a single tick and exit")
    mode.add_argument("--dry-run", action="store_true", help="list what a tick would run, without running it")
    parser.add_argument(
        "--tick-interval", type=int, default=60,
        help="seconds between ticks in --loop mode; also the cadence Sentry expects a check-in at",
    )
    args = parser.parse_args(argv)

    configure_logging(settings.log_level)
    if not _schema_ready():
        # Starting anyway would fail every scope on every tick and flood Sentry; production
        # migrations are a deliberate manual step, so say exactly what is missing and stop.
        log.error("the job_runs table does not exist -- apply migration 051_worker_jobs.sql, then start the worker")
        return 2

    catalog = build_catalog()
    ctx = default_context()

    if args.dry_run:
        outcomes = tick(catalog, ctx, dry_run=True)
        for outcome in outcomes:
            if outcome.status == "would_run":
                print(f"would run {outcome.job} for {outcome.scope_key}")
        print(f"dry run: {_summarize(outcomes)}")
        return 0

    if args.once:
        log.info("tick complete: %s", _summarize(_monitored_tick(catalog, ctx, args.tick_interval)))
        return 0

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    log.info("worker started (tick every %ss, enabled=%s)", args.tick_interval, settings.worker_enabled)
    while not stop.is_set():
        try:
            log.info("tick complete: %s", _summarize(_monitored_tick(catalog, ctx, args.tick_interval)))
        except Exception:  # noqa: BLE001 -- a failed tick must never end the loop
            log.exception("tick failed")
            sentry_sdk.capture_exception()
        stop.wait(args.tick_interval)
    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    init_sentry("worker")
    sys.exit(main())
