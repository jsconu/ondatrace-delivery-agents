"""Manual driver for hand-testing the Portfolio Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.portfolio_agent.cli rollup --org-id <uuid>
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    rollup = subparsers.add_parser("rollup")
    rollup.add_argument("--org-id", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "rollup":
            result = run_portfolio_rollup(conn, args.org_id)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:portfolio_agent")
    main()
