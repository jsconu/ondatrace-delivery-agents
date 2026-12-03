"""Manual driver for hand-testing the Status Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.status_agent.cli check --org-id <uuid> --project-id <uuid>
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.status_agent.agent import run_status_check


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check")
    check.add_argument("--org-id", required=True)
    check.add_argument("--project-id", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "check":
            result = run_status_check(conn, args.org_id, args.project_id)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:status_agent")
    main()
