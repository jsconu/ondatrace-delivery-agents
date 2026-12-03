"""Manual driver for hand-testing the Digest Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.digest.cli generate --org-id <uuid> --period daily|weekly|monthly

Meant to be triggered by 3 separate OS-scheduler jobs (daily/weekly/monthly), same "plain CLI
subcommand, no in-process scheduler" precedent as calibration_pipeline's discover-sources and
Orchestrator's scheduled-cycle -- see README.md's Calibration pipeline section for the exact
schtasks/cron wiring pattern.
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.digest.agent import run_digest_generation
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser("generate")
    generate.add_argument("--org-id", required=True)
    generate.add_argument("--period", required=True, choices=["daily", "weekly", "monthly"])

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "generate":
            result = run_digest_generation(conn, args.org_id, args.period)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:digest")
    main()
