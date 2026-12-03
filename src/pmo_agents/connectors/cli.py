"""Manual driver for hand-testing the connector layer against a real Postgres database. No LLM
involvement anywhere in this feature, so no ANTHROPIC_API_KEY is needed for any of these commands.

Usage:
    python -m pmo_agents.connectors.cli add-connector --org-id <uuid> --project-id <uuid> \\
        --type fake_ppm --category ppm [--config '{"scripted_tasks": [...]}']
    python -m pmo_agents.connectors.cli sync-tasks --org-id <uuid> --connector-id <uuid>
    python -m pmo_agents.connectors.cli sync-comms --org-id <uuid> --connector-id <uuid>
    python -m pmo_agents.connectors.cli approve-draft --org-id <uuid> --draft-id <uuid>
    python -m pmo_agents.connectors.cli reject-draft --org-id <uuid> --draft-id <uuid> [--reason "..."]
    python -m pmo_agents.connectors.cli send-draft --org-id <uuid> --draft-id <uuid> --connector-id <uuid> [--channel "#team"]

    # Phase 45: connect to a real MCP server (the bundled demo one, here) instead of the fake:
    python -m pmo_agents.connectors.cli add-connector --org-id <uuid> --project-id <uuid> \\
        --type mcp_ppm --category ppm \\
        --config '{"command": "python", "args": ["-m", "pmo_agents.connectors.demo_mcp_server"]}'
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pmo_agents.connectors import tools
from pmo_agents.connectors.delivery import send_comms_draft
from pmo_agents.connectors.sync import sync_comms_messages, sync_ppm_tasks, sync_signal_messages
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_connector = subparsers.add_parser("add-connector")
    add_connector.add_argument("--org-id", required=True)
    add_connector.add_argument("--project-id")
    add_connector.add_argument("--type", required=True, dest="connector_type")
    add_connector.add_argument("--category", required=True, choices=["ppm", "comms", "signal"])
    add_connector.add_argument("--config", default="{}")
    add_connector.add_argument("--credentials", default="{}")
    add_connector.add_argument("--credentials-file", help="Read credentials from a protected JSON file instead of shell history")
    add_connector.add_argument("--display-name", default=None)

    sync_tasks = subparsers.add_parser("sync-tasks")
    sync_tasks.add_argument("--org-id", required=True)
    sync_tasks.add_argument("--connector-id", required=True)

    sync_comms = subparsers.add_parser("sync-comms")
    sync_comms.add_argument("--org-id", required=True)
    sync_comms.add_argument("--connector-id", required=True)

    sync_signal = subparsers.add_parser("sync-signals")
    sync_signal.add_argument("--org-id", required=True)
    sync_signal.add_argument("--connector-id", required=True)

    approve_draft = subparsers.add_parser("approve-draft")
    approve_draft.add_argument("--org-id", required=True)
    approve_draft.add_argument("--draft-id", required=True)
    approve_draft.add_argument("--approved-by", default=None)

    reject_draft = subparsers.add_parser("reject-draft")
    reject_draft.add_argument("--org-id", required=True)
    reject_draft.add_argument("--draft-id", required=True)
    reject_draft.add_argument("--reason", default=None)

    send_draft = subparsers.add_parser("send-draft")
    send_draft.add_argument("--org-id", required=True)
    send_draft.add_argument("--draft-id", required=True)
    send_draft.add_argument("--connector-id", required=True)
    send_draft.add_argument("--channel", default=None)

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "add-connector":
            connector_id = tools.create_org_connector(
                conn, args.org_id, args.project_id, args.connector_type, args.category,
                config=json.loads(args.config), credentials=json.loads(Path(args.credentials_file).read_text() if args.credentials_file else args.credentials),
                display_name=args.display_name,
            )
            result = {"connector_id": connector_id}
        elif args.command == "sync-tasks":
            result = sync_ppm_tasks(conn, args.org_id, args.connector_id)
        elif args.command == "sync-signals":
            result = sync_signal_messages(conn, args.org_id, args.connector_id)
        elif args.command == "sync-comms":
            result = sync_comms_messages(conn, args.org_id, args.connector_id)
        elif args.command == "approve-draft":
            result = tools.mark_draft_approved(conn, args.org_id, args.draft_id, args.approved_by)
        elif args.command == "reject-draft":
            result = tools.reject_draft(conn, args.org_id, args.draft_id, args.reason)
        elif args.command == "send-draft":
            result = send_comms_draft(conn, args.org_id, args.draft_id, args.connector_id, args.channel)
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:connectors")
    main()

