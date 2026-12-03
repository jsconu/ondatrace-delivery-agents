"""Manual driver for hand-testing the Orchestrator Agent against a real Postgres database and
(optionally) the real Claude API (used only by whichever specialist a workflow dispatches to --
Orchestrator's own logic makes no LLM calls).

Usage:
    python -m pmo_agents.orchestrator_agent.cli scheduled-cycle --org-id <uuid>
    python -m pmo_agents.orchestrator_agent.cli status-query --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.orchestrator_agent.cli portfolio-view --org-id <uuid>
    python -m pmo_agents.orchestrator_agent.cli new-project --org-id <uuid> --message "..."
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.orchestrator_agent.agent import (
    get_portfolio_view,
    get_status_on_demand,
    route_new_project_intake,
    run_scheduled_cycle,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    scheduled = subparsers.add_parser("scheduled-cycle")
    scheduled.add_argument("--org-id", required=True)

    status_query = subparsers.add_parser("status-query")
    status_query.add_argument("--org-id", required=True)
    status_query.add_argument("--project-id", required=True)

    portfolio_view = subparsers.add_parser("portfolio-view")
    portfolio_view.add_argument("--org-id", required=True)

    new_project = subparsers.add_parser("new-project")
    new_project.add_argument("--org-id", required=True)
    new_project.add_argument("--message", required=True)
    new_project.add_argument("--project-id", required=False, default=None)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "scheduled-cycle":
            result = run_scheduled_cycle(conn, args.org_id)
        elif args.command == "status-query":
            result = get_status_on_demand(conn, args.org_id, args.project_id)
        elif args.command == "portfolio-view":
            result = get_portfolio_view(conn, args.org_id)
        elif args.command == "new-project":
            result = route_new_project_intake(conn, args.org_id, args.message, args.project_id)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:orchestrator_agent")
    main()
