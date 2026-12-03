"""Manual driver for hand-running the Retrospective Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.retrospective_agent.cli generate --org-id <uuid> --project-id <uuid>

CLI-only by design (Phase 34) -- run this once a project's status is 'closed'; no webapp route
triggers it.
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.retrospective_agent.agent import run_project_retrospective


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser("generate")
    generate.add_argument("--org-id", required=True)
    generate.add_argument("--project-id", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "generate":
            result = run_project_retrospective(conn, args.org_id, args.project_id)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:retrospective_agent")
    main()
