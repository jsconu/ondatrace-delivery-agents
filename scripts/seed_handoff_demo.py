"""Seed the two-PM handoff demo: a decision one PM approves reaches the PM whose launch it puts at risk.

Fictional story (no customer data):
- Priya runs Vendor Integration. Her plan lives in Smartsheet: vendor testing finishes May 1.
- A Teams sprint update says the vendor's test environment slipped, so testing moves to May 15.
- Marcus runs Customer Launch. His cutover task waits on vendor testing, and Salesforce carries a
  customer go-live commitment of May 12.
- Dana is the PMO director (a leader).

The dependency between the two projects was confirmed earlier, so the demo starts with Priya's
review. On stage: Priya accepts the May 15 date (Today -> the proposal -> Accept). Then sign in as
Marcus: Today shows the follow-through on Customer Launch, with the approved date, why it changed
and the May 12 commitment it now misses. End on Dana's view of the portfolio.

    python scripts/seed_handoff_demo.py

Runs against DATABASE_URL (refuses anything but localhost), rebuilds the demo org each time and
uses no AI. docs/handoff_demo.md has the seven-minute talk track.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from psycopg.conninfo import conninfo_to_dict  # noqa: E402

from pmo_agents import pilot_setup  # noqa: E402
from pmo_agents.config import settings  # noqa: E402
from pmo_agents.db import get_conn  # noqa: E402
from pmo_agents.entitlements import grant_entitlement  # noqa: E402
from pmo_agents.portfolio_intelligence.claims import record_claim  # noqa: E402
from pmo_agents.schedule.sources import record_task_source  # noqa: E402
from pmo_agents.state_change_execution import accept_state_change_proposal  # noqa: E402
from pmo_agents.state_change_proposals import create_state_change_proposal  # noqa: E402
from webapp import queries  # noqa: E402
from webapp.auth import hash_password  # noqa: E402
from webapp.terms import TERMS_VERSION  # noqa: E402

ORG_NAME = "Harbor Valley Health PMO (demo)"
PASSWORD = "demo12345"
PEOPLE = {  # the first person becomes the Owner
    "dana": ("dana.director@ondatrace.local", "leader"),
    "priya": ("priya.pm@ondatrace.local", "project_manager"),
    "marcus": ("marcus.pm@ondatrace.local", "project_manager"),
}
TESTING_DONE = date(2027, 5, 1)
TESTING_MOVED = date(2027, 5, 15)
GO_LIVE_COMMITMENT = date(2027, 5, 12)
ENTITLED_AGENTS = ("intake", "backlog_ba", "status", "risk", "comms", "portfolio",
                   "project_signals", "retrospective", "task_updates", "digest")


def _local_only() -> None:
    host = conninfo_to_dict(settings.database_url or "").get("host")
    if host not in ("localhost", "127.0.0.1"):
        raise SystemExit("The handoff demo seeds a local database only.")


def reset(conn) -> None:
    conn.execute("DELETE FROM orgs WHERE name = %s", (ORG_NAME,))
    for email, _ in PEOPLE.values():
        conn.execute("DELETE FROM users WHERE lower(email) = lower(%s)", (email,))


def make_people(conn, org_id: str) -> dict:
    ids = {}
    for key, (email, role) in PEOPLE.items():
        user = queries.create_user(conn, email, hash_password(PASSWORD), [org_id])
        ids[key] = user["user_id"]
        conn.execute("INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (user["user_id"], TERMS_VERSION))
        conn.execute("UPDATE users SET email_verified_at = now() WHERE id = %s", (user["user_id"],))
        pilot_setup.set_leader(conn, org_id, user["user_id"], role == "leader")
    return ids


def make_project(conn, org_id: str, name: str, sponsor: str, manager_id: str) -> str:
    project_id = str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, operating_mode, sponsor, problem_statement, objectives) "
        "VALUES (%s, %s, 'finalized', 'coaching', %s, %s, %s) RETURNING id",
        (org_id, name, sponsor, f"Deliver {name} on the committed dates.",
         '["Protect the customer commitment", "Surface material changes early"]'),
    ).fetchone()["id"])
    conn.execute("INSERT INTO project_members (project_id, user_id, role, added_by) VALUES (%s, %s, 'manager', 'demo')",
                 (project_id, manager_id))
    return project_id


def make_task(conn, project_id: str, title: str, due: date | None, status: str = "in_progress") -> str:
    return str(conn.execute(
        "INSERT INTO tasks (project_id, title, status, due_date) VALUES (%s, %s, %s, %s) RETURNING id",
        (project_id, title, status, due),
    ).fetchone()["id"])


def seed(conn) -> dict:
    reset(conn)
    org_id = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot, billing_exempt, automation_enabled) VALUES (%s, true, true, false) RETURNING id",
        (ORG_NAME,),
    ).fetchone()["id"])
    for agent in ENTITLED_AGENTS:
        grant_entitlement(conn, org_id, agent)
    people = make_people(conn, org_id)
    # The pilot's setup is already done: sources, meetings and the outcome the director is after.
    pilot_setup.set_sources(conn, org_id, ["teams", "smartsheet", "salesforce"])
    pilot_setup.set_meeting_tools(conn, org_id, ["teams"], participants_told=True)
    pilot_setup.set_outcome(conn, org_id, "A decision one PM makes reaches every PM it affects in time to act.",
                            people["dana"], ["Customer go-live May 12, 2027"])

    vendor = make_project(conn, org_id, "Vendor Integration", "VP Operations", people["priya"])
    launch = make_project(conn, org_id, "Customer Launch", "VP Customer Success", people["marcus"])
    testing = make_task(conn, vendor, "Vendor integration testing", TESTING_DONE)
    record_task_source(conn, testing, "smartsheet", "Vendor Integration plan, row 14", external_source="smartsheet",
                       external_id="row-14", fields=["due_date"], observed_values={"due_date": TESTING_DONE.isoformat()},
                       url="https://app.smartsheet.com/sheets/demo-vendor-integration")
    make_task(conn, vendor, "Sign off vendor security review", date(2027, 4, 20), status="done")
    cutover = make_task(conn, launch, "Customer cutover rehearsal", date(2027, 5, 8))
    make_task(conn, launch, "Customer go-live", GO_LIVE_COMMITMENT, status="not_started")
    conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)", (cutover, testing))

    commitment = str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, source_url) VALUES (%s, 'salesforce_signal', "
        "'Account executive', %s, 'https://example.my.salesforce.com/lightning/r/Opportunity/demo/view') RETURNING id",
        (org_id, f"Customer Launch go-live committed to the customer for May {GO_LIVE_COMMITMENT.day}, "
                 f"{GO_LIVE_COMMITMENT.year}."),
    ).fetchone()["id"])
    record_claim(conn, org_id=org_id, project_id=launch, subject_type="project", subject_id=launch,
                 predicate="committed_delivery_date", value=GO_LIVE_COMMITMENT.isoformat(),
                 evidence_refs=[{"source": "salesforce_signal", "message_id": commitment}])

    # Confirmed before the demo: Customer Launch's cutover waits on vendor testing.
    from pmo_agents import today_scan
    today_scan.scan_now(conn, org_id)
    link = conn.execute(
        "SELECT id FROM state_change_proposals WHERE org_id = %s AND target_type = 'execution_relationship' "
        "AND status = 'open'", (org_id,),
    ).fetchone()
    if link is None:
        raise SystemExit("Ondatrace didn't propose the Vendor Integration -> Customer Launch dependency.")
    accept_state_change_proposal(conn, org_id, str(link["id"]), reviewed_by="Marcus (Customer Launch PM)",
                                 review_reason="Cutover rehearsal needs vendor testing finished.",
                                 accepted_by_user_id=people["marcus"])

    update = str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'teams_signal', "
        "'Vendor Integration sprint channel', %s) RETURNING id",
        (org_id, "Sprint 9 update: the vendor's test environment won't be ready until late April. "
                 "Integration testing now finishes May 15 instead of May 1. Priya to confirm the new date."),
    ).fetchone()["id"])
    proposal = create_state_change_proposal(
        conn, org_id=org_id, project_id=vendor, inbox_message_id=update, target_type="task", target_id=testing,
        field_name="due_date", current_value=TESTING_DONE.isoformat(), proposed_value=TESTING_MOVED.isoformat(),
        rationale="The Teams sprint update says the vendor's test environment slipped, so testing finishes May 15.",
        evidence_refs=[{"source": "teams_signal", "message_id": update}], confidence=0.85,
    )
    return {"org_id": org_id, "people": people, "proposal": proposal, "testing": testing, "launch": launch}


def main() -> None:
    _local_only()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    with get_conn() as conn:
        data = seed(conn)
        conn.commit()
    print(f"Seeded {ORG_NAME}. Every password is {PASSWORD}.")
    for key, (email, role) in PEOPLE.items():
        print(f"  {key.title():7} {email}  ({role.replace('_', ' ')})")
    print("Start: sign in as Priya, open the vendor testing change on Today, and accept May 15.")


if __name__ == "__main__":
    main()
