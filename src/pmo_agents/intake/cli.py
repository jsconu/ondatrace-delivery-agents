"""Manual REPL driver for hand-testing the Intake Agent end-to-end against a real Postgres
database and (optionally) the real Claude API.

Usage:
    python -m pmo_agents.intake.cli --org-id <uuid> [--project-id <uuid>]
"""

from __future__ import annotations

import argparse

from pmo_agents.db import get_conn
from pmo_agents.intake.agent import run_intake_turn
from pmo_agents.observability import init_sentry


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--project-id", default=None)
    args = parser.parse_args()

    project_id = args.project_id
    print("Intake Agent — type your answers, Ctrl+C to exit (session is saved after every turn).")
    message = input("You: ")

    while True:
        with get_conn() as conn:
            result = run_intake_turn(
                conn, args.org_id, message, project_id=project_id
            )
            conn.commit()

        project_id = result["project_id"]
        print(f"Agent: {result['assistant_message']}")

        if result["is_finalized"]:
            print(f"\nCharter finalized for project {project_id}.")
            break

        message = input("You: ")


if __name__ == "__main__":
    init_sentry("cli:intake")
    main()
