"""Manual driver for hand-testing the Backlog/BA Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.backlog_ba.cli decompose --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.backlog_ba.cli inbound --org-id <uuid> --project-id <uuid> --text "..."
    python -m pmo_agents.backlog_ba.cli groom --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.backlog_ba.cli next --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.backlog_ba.cli accept-deliverable --org-id <uuid> --project-id <uuid> --backlog-item-id <uuid> --accepted-by "Jane Doe"
    python -m pmo_agents.backlog_ba.cli close-project --org-id <uuid> --project-id <uuid>
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.backlog_ba.agent import (
    get_next_up,
    handle_inbound_request,
    run_grooming,
    run_initial_decomposition,
)
from pmo_agents.backlog_ba.tools import accept_deliverable, close_project
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("decompose", "groom", "next"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--org-id", required=True)
        sub.add_argument("--project-id", required=True)

    inbound = subparsers.add_parser("inbound")
    inbound.add_argument("--org-id", required=True)
    inbound.add_argument("--project-id", required=True)
    inbound.add_argument("--text", required=True)

    accept = subparsers.add_parser("accept-deliverable")
    accept.add_argument("--org-id", required=True)
    accept.add_argument("--project-id", required=True)
    accept.add_argument("--backlog-item-id", required=True)
    accept.add_argument("--accepted-by", required=True)

    close = subparsers.add_parser("close-project")
    close.add_argument("--org-id", required=True)
    close.add_argument("--project-id", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "decompose":
            result = run_initial_decomposition(conn, args.org_id, args.project_id)
        elif args.command == "inbound":
            result = handle_inbound_request(conn, args.org_id, args.project_id, args.text)
        elif args.command == "groom":
            result = run_grooming(conn, args.org_id, args.project_id)
        elif args.command == "next":
            result = get_next_up(conn, args.org_id, args.project_id)
        elif args.command == "accept-deliverable":
            result = accept_deliverable(conn, args.project_id, args.backlog_item_id, args.accepted_by)
        elif args.command == "close-project":
            result = close_project(conn, args.org_id, args.project_id)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:backlog_ba")
    main()
