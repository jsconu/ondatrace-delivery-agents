"""Manual driver for hand-testing the Risk Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.risk_agent.cli scan --org-id <uuid> --project-id <uuid>
    python -m pmo_agents.risk_agent.cli resolve-issue --org-id <uuid> --project-id <uuid> --issue-id <uuid> --resolved-by "Jane Doe" [--notes "..."]
    python -m pmo_agents.risk_agent.cli wont-fix-issue --org-id <uuid> --project-id <uuid> --issue-id <uuid> --resolved-by "Jane Doe" [--notes "..."]
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.risk_agent.tools import mark_issue_wont_fix, resolve_issue


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan")
    scan.add_argument("--org-id", required=True)
    scan.add_argument("--project-id", required=True)

    for name in ("resolve-issue", "wont-fix-issue"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--org-id", required=True)
        sub.add_argument("--project-id", required=True)
        sub.add_argument("--issue-id", required=True)
        sub.add_argument("--resolved-by", required=True)
        sub.add_argument("--notes", default=None)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "scan":
            result = run_risk_scan(conn, args.org_id, args.project_id)
        elif args.command == "resolve-issue":
            result = resolve_issue(conn, args.project_id, args.issue_id, args.resolved_by, args.notes)
        elif args.command == "wont-fix-issue":
            result = mark_issue_wont_fix(conn, args.project_id, args.issue_id, args.resolved_by, args.notes)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:risk_agent")
    main()
