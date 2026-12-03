"""Manual driver for hand-testing the Help Bot against a real Postgres database and (optionally)
the real Claude API.

Usage:
    python -m pmo_agents.help_agent.cli ask --user-id <uuid> --message "How do I close a project?"
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.db import get_conn
from pmo_agents.help_agent.agent import run_help_turn
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    ask = subparsers.add_parser("ask")
    ask.add_argument("--user-id", required=True)
    ask.add_argument("--message", required=True)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "ask":
            result = run_help_turn(conn, args.user_id, args.message)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:help_agent")
    main()
