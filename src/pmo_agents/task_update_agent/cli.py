"""Manual driver for hand-testing the Task Update Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.task_update_agent.cli scan --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.task_update_agent.cli approve --org-id <uuid> --project-id <uuid> --log-id <uuid> --reviewed-by "Jane Doe"
    python -m pmo_agents.task_update_agent.cli reject --org-id <uuid> --project-id <uuid> --log-id <uuid> --reviewed-by "Jane Doe"
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.task_update_agent.agent import run_task_update_scan
from pmo_agents.task_update_agent.tools import apply_pending_task_update, reject_pending_task_update


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan")
    scan.add_argument("--org-id", required=True)
    scan.add_argument("--project-id", required=True)

    for name in ("approve", "reject"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--org-id", required=True)
        sub.add_argument("--project-id", required=True)
        sub.add_argument("--log-id", required=True)
        sub.add_argument("--reviewed-by", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "scan":
            result = run_task_update_scan(conn, args.org_id, args.project_id)
        elif args.command == "approve":
            result = apply_pending_task_update(conn, args.project_id, args.log_id, args.reviewed_by)
        elif args.command == "reject":
            result = reject_pending_task_update(conn, args.project_id, args.log_id, args.reviewed_by)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:task_update_agent")
    main()
