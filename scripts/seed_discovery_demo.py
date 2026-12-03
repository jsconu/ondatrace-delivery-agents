"""Seed a source-first discovery demo with no pre-created Ondatrace projects.

This is intentionally separate from seed_demo.py. It demonstrates:
messy signals -> alternate names -> discovered work -> human confirmation/correction.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Run as `python scripts/seed_discovery_demo.py`, which puts scripts/ -- not the repository root -- first on
# the import path, and webapp/ is not part of the installed package. Add the root explicitly so
# project modules resolve the same way they do under pytest (the same fix as
# scripts/railway_predeploy.py).
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pmo_agents.db import get_conn
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.observability import init_sentry
from pmo_agents.workspace_discovery import refresh_workspace_discovery
from webapp import queries
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

ORG_NAME = "Ondatrace Discovery Demo"
EMAIL = "discovery@ondatrace.local"
PASSWORD = "demo12345"


def add_signal(conn, org_id: str, source: str, author: str, body: str, name: str, rationale: str):
    message_id = queries.insert_inbox_message(conn, org_id, source, author, body)
    conn.execute(
        "UPDATE inbox_messages SET status = 'reviewed' WHERE id = %s",
        (message_id,),
    )
    conn.execute(
        """
        INSERT INTO project_suggestions (
          org_id, inbox_message_id, suggested_name, rationale, status
        )
        VALUES (%s, %s, %s, %s, 'open')
        """,
        (org_id, message_id, name, rationale),
    )


def main() -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM orgs WHERE name = %s", (ORG_NAME,))
        conn.execute("DELETE FROM users WHERE lower(email) = lower(%s)", (EMAIL,))

        org_id = str(
            conn.execute(
                "INSERT INTO orgs (name) VALUES (%s) RETURNING id", (ORG_NAME,)
            ).fetchone()["id"]
        )
        grant_entitlement(conn, org_id, "project_signals")
        grant_entitlement(conn, org_id, "intake")

        queries.create_user(conn, EMAIL, hash_password(PASSWORD), [org_id])
        user = queries.get_user_by_email(conn, EMAIL)
        conn.execute(
            "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            (user["id"], TERMS_VERSION),
        )

        add_signal(
            conn,
            org_id,
            "outlook_email",
            "maya.patel@example.com",
            "For Customer Portal, we need security review, enablement, and a launch plan by 2026-11-15.",
            "Customer Portal",
            "The email describes coordinated cross-functional portal work with a launch commitment.",
        )
        add_signal(
            conn,
            org_id,
            "slack",
            "alex.chen",
            "Portal Phase 2 is blocked until identity integration is ready. Training also needs the final flow.",
            "Customer Portal Phase 2",
            "The message describes a coordinated portal phase with technical and training dependencies.",
        )
        add_signal(
            conn,
            org_id,
            "meeting_transcript",
            "Weekly CX review",
            "The team called the effort 'CX Portal' and discussed launch readiness, training, and security sign-off.",
            "CX Portal",
            "The meeting describes the same kind of multi-team portal launch work under another name.",
        )

        add_signal(
            conn,
            org_id,
            "gmail_email",
            "finance-ops@example.com",
            "Payroll Migration needs vendor mapping, cutover planning, and employee communications before the 2027 conversion.",
            "Payroll Migration",
            "The email describes a separate coordinated migration effort.",
        )

        result = refresh_workspace_discovery(conn, org_id)
        conn.commit()

    print(f"Discovery demo org id: {org_id}")
    print(f"Login: {EMAIL} / {PASSWORD}")
    print(f"Candidates: {result['candidates']}")
    print("Start: uvicorn webapp.main:app --reload --port 8000")
    print("Open: http://localhost:8000/login -> Today")


if __name__ == "__main__":
    init_sentry("script:seed_discovery_demo")
    main()
