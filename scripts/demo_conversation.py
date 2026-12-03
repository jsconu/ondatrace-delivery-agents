"""One-off script: runs a scripted stakeholder conversation through the REAL Claude API (not
FakeLLMClient) and prints the transcript, so it can be reviewed as a demo without needing an
interactive terminal. Requires ANTHROPIC_API_KEY in .env and a seeded dev org.
"""

from __future__ import annotations

import sys

from pmo_agents.db import get_conn
from pmo_agents.intake.agent import run_intake_turn
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.observability import init_sentry

MESSAGES = [
    "We need something to help the marketing team track campaign requests.",
    "Let's call it Campaign Tracker. Sarah Kim is the sponsor. Right now requests come in over "
    "email and get lost, so nothing has a clear owner or deadline.",
    "Budget is around $30k to $50k.",
    "Actually, I need to correct that - it's really $80k, we got more funding approved.",
    "Yes, $80k is right, we just got sign-off last week.",
    "Objectives: give every request an owner and a due date, and let people see status without "
    "asking. Success looks like: no request sits untouched for more than 2 days. In scope: a "
    "shared queue and status view. Out of scope: budget/spend tracking, that's a separate tool.",
    "That covers everything I know for now - go ahead and finalize it.",
]


def main() -> None:
    org_id = sys.argv[1] if len(sys.argv) > 1 else None
    if not org_id:
        print("Usage: demo_conversation.py <org-id>")
        sys.exit(1)

    client = ClaudeClient()
    project_id = None

    for i, message in enumerate(MESSAGES, start=1):
        print(f"\n--- Turn {i} ---")
        print(f"Stakeholder: {message}")
        with get_conn() as conn:
            result = run_intake_turn(conn, org_id, message, project_id=project_id, llm_client=client)
            conn.commit()
        project_id = result["project_id"]
        print(f"Agent: {result['assistant_message']}")
        if result["is_finalized"]:
            print(f"\n=== Charter finalized for project {project_id} ===")
            break


if __name__ == "__main__":
    init_sentry("script:demo_conversation")
    main()
