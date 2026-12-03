"""Manual driver for hand-testing the Comms Agent against a real Postgres database and
(optionally) the real Claude API.

Usage:
    python -m pmo_agents.comms_agent.cli draft --org-id <uuid> --audience internal_team \
        --source-refs '[{"source_type": "status", "source_id": "<uuid>"}]'
"""

from __future__ import annotations

import argparse
import json

from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    draft = subparsers.add_parser("draft")
    draft.add_argument("--org-id", required=True)
    draft.add_argument("--audience", required=True, choices=["internal_team", "client_stakeholder", "executive", "escalation"])
    draft.add_argument("--source-refs", required=True, help="JSON list of {source_type, source_id}")

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "draft":
            source_refs = json.loads(args.source_refs)
            result = run_comms_draft(conn, args.org_id, source_refs, args.audience)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:comms_agent")
    main()
