"""Manual driver for hand-testing Project Signal Agent against a real Postgres database and
(optionally) the real Claude API. Meant to be run on a schedule via the OS's own scheduler (same
precedent as calibration_pipeline's weekly discovery job) -- no built-in scheduler here.

Usage:
    python -m pmo_agents.project_signal_agent.cli scan --org-id <uuid> [--max-messages 50]
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan")
    scan.add_argument("--org-id", required=True)
    scan.add_argument("--max-messages", type=int, default=50)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "scan":
            result = scan_inbox_for_project_signals(conn, args.org_id, max_messages=args.max_messages)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:project_signal_agent")
    main()
