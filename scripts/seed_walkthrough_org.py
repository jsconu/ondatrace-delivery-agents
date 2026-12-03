"""A fictional organization for the first real-Claude walkthrough (Step 1 of
docs/implementation/claude-experience-and-pcc-pilot-plan.md).

It creates a separate organization, "Kestrel Walkthrough (fictional)", whose Today holds exactly three items. The real
follow-through code builds them from seeded records, so their wording is what a partner would see today:

1. Actionable. Kevin approved moving the SSO token service (PLAT-412, Platform API) to the end of Sprint 25. Portal 2.0's
   "SSO login live" waits on it, and Tom promised Acme in sent mail that SSO would be live a week earlier, ahead of a $420K
   renewal. The right action is to act.
2. Looks like a problem, already resolved. The same approval has to reach Jira, and Jira already shows the new date. The
   right action is to close it, or to see that nothing is left to do.
3. Stale source. Morgan approved moving the Data Migration cutover rehearsal (DM-88). The Data Migration Jira has not been
   read for eight days, and its last reading shows the old date. The right action is to change nothing until it is current.

Automatic checks are off for this organization, so the worker never syncs, analyses or emails it, and what a tester sees is
exactly what was seeded. The seeded messages are marked as already reviewed, so Claude is not pulled into triage. No model
call, no AI spend. People, companies, tickets and links are fictional (links use example.com).

    python scripts/seed_walkthrough_org.py --member pm@example.com          create it, add a PM
    python scripts/seed_walkthrough_org.py --member pm@example.com --reset  rebuild it from scratch
    python scripts/seed_walkthrough_org.py --with-proposal                  add one pending date change, for testing Approve
    python scripts/seed_walkthrough_org.py --check                          print Today as the first member sees it

--member (repeatable) adds an existing Ondatrace account, by email or user id, as a project manager on all three projects,
with Portfolio access. Run it again with --member after inviting someone new; it only adds them. Invite people who have no
account first. --owner makes an existing account the organization's Owner.
It refuses to run against production unless --allow-production is given, and --reset only ever deletes the organization
with this exact name whose projects are all ones this script creates.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

ORG_NAME = "Kestrel Walkthrough (fictional)"
PLATFORM, PORTAL, MIGRATION = "Platform API", "Portal 2.0", "Data Migration"
PROJECTS = (PLATFORM, PORTAL, MIGRATION)
ENTITLED_AGENTS = ("intake", "backlog_ba", "status", "risk", "comms", "portfolio",
                   "project_signals", "retrospective", "task_updates", "digest")
LINK = "https://kestrel-demo.example.com"
TRIAGE_NOTE = "Seeded fictional walkthrough data. Already reflected in the records, so there is nothing to triage."


def _iso(day: date) -> str:
    return day.isoformat()


def _message(conn, org_id: str, source: str, author: str, body: str, when: datetime, role: str = "delivery_owner") -> str:
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, occurred_at, actor_role, authority_scope, "
        "direct_observation, source_reliability, is_personal) "
        "VALUES (%s, %s, %s, %s, %s, %s, 'delivery', true, .8, false) RETURNING id",
        (org_id, source, author, body, when, role)).fetchone()["id"])


def _project(conn, org_id: str, name: str, sponsor: str, target: date) -> str:
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, operating_mode, sponsor, target_completion_date) "
        "VALUES (%s, %s, 'finalized', 'coaching', %s, %s) RETURNING id",
        (org_id, name, sponsor, _iso(target))).fetchone()["id"])


def _task(conn, project_id: str, title: str, due: date, owner: str) -> str:
    # Not schedule.tools.create_task: that records the task as added in Ondatrace, and these stand for Jira tickets,
    # whose readings are recorded separately with record_task_source.
    return str(conn.execute(
        "INSERT INTO tasks (project_id, title, status, owner, due_date) VALUES (%s, %s, 'in_progress', %s, %s) RETURNING id",
        (project_id, title, owner, due)).fetchone()["id"])


def _approve(conn, org_id: str, project_id: str, task_id: str, old: date, new: date, reason: str, evidence: list,
             by: str) -> str:
    from pmo_agents.state_change_execution import accept_state_change_proposal
    from pmo_agents.state_change_proposals import create_state_change_proposal
    proposal = create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="task", target_id=task_id, field_name="due_date",
        current_value=_iso(old), proposed_value=_iso(new), rationale=reason, evidence_refs=evidence)
    accept_state_change_proposal(conn, org_id, proposal, reviewed_by=by, review_reason=reason)
    return str(proposal)


def _mark_triaged(conn, org_id: str, message_ids: list[str], now: datetime) -> None:
    """Record the seeded messages as already reviewed, so Claude isn't pulled into triage."""
    from pmo_agents.assistant_triage import record_reviewed_without_change
    record_reviewed_without_change(conn, org_id, message_ids, TRIAGE_NOTE, now=now)


def _stale_jira(conn, org_id: str, project_id: str, now: datetime) -> str:
    """A Data Migration Jira connection whose last good check was eight days ago and whose sign-in fails since."""
    connector = str(conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category, display_name, enabled, last_synced_at) "
        "VALUES (%s, %s, 'jira', 'ppm', 'Jira (Data Migration)', true, %s) RETURNING id",
        (org_id, project_id, now - timedelta(days=8))).fetchone()["id"])
    runs = [(now - timedelta(days=8), "succeeded", None)] + [
        (now - timedelta(days=d, hours=3), "failed", "401 Unauthorized: the access token has expired") for d in (6, 4, 2, 0)]
    for finished, status, error in runs:
        conn.execute(
            "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error, result) "
            "VALUES ('connector_sync', %s, %s, %s, %s, %s, %s, %s::jsonb)",
            (connector, org_id, status, finished - timedelta(seconds=20), finished, error,
             json.dumps({"tasks_seen": 14} if status == "succeeded" else {})))
    return connector


def _account(conn, who: str) -> tuple[str, str]:
    """(id, email) of an existing account, given by email or by user id (an id keeps the email out of remote command
    lines)."""
    try:
        row = conn.execute("SELECT id, email FROM users WHERE id = %s", (str(uuid.UUID(who)),)).fetchone()
    except ValueError:
        row = conn.execute("SELECT id, email FROM users WHERE lower(email) = lower(%s)", (who,)).fetchone()
    if row is None:
        raise SystemExit(f"{who} has no Ondatrace account. Invite them first, then run this again.")
    return str(row["id"]), row["email"]


def add_members(conn, org_id: str, members: list[str], owner: str | None = None) -> list[str]:
    """Project manager on all three projects with Portfolio access; the owner also becomes the organization's Owner.
    Safe to run again, for example after a newly invited PM has signed up."""
    # Memberships go through the product's one grant path (webapp.queries), where the organization's first member
    # becomes its Owner, so the Owner is granted first.
    from pmo_agents.project_members import set_project_member
    from webapp import queries
    people = [_account(conn, who) for who in members]
    if owner:
        owner_id, owner_email = _account(conn, owner)
        queries.grant_org_access(conn, owner_email, org_id)
        queries.set_org_member_owner_flag(conn, org_id, owner_id, True)
    projects = [str(r["id"]) for r in conn.execute("SELECT id FROM projects WHERE org_id = %s", (org_id,)).fetchall()]
    for person, email in people:
        queries.grant_org_access(conn, email, org_id)
        queries.set_org_member_area_access(conn, org_id, person, True, True)
        for project in projects:
            set_project_member(conn, org_id, project, person, "manager")
    return [person for person, _ in people]


def find_org(conn) -> str | None:
    row = conn.execute("SELECT id FROM orgs WHERE name = %s", (ORG_NAME,)).fetchone()
    return str(row["id"]) if row else None


def reset(conn) -> bool:
    """Delete the walkthrough organization, only if it is the one this script made."""
    org_id = find_org(conn)
    if org_id is None:
        return False
    names = {r["project_name"] for r in conn.execute("SELECT project_name FROM projects WHERE org_id = %s", (org_id,))}
    if not names <= set(PROJECTS):
        raise SystemExit(f"Refusing to delete {ORG_NAME}: it has projects this script did not create ({sorted(names - set(PROJECTS))}).")
    conn.execute("DELETE FROM orgs WHERE id = %s", (org_id,))
    return True


def seed(conn, members: list[str], owner: str | None = None, today: date | None = None) -> dict:
    """Build the organization and its three items. Returns ids for checks."""
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.portfolio_intelligence.claims import record_claim
    from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
    from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
    from pmo_agents.schedule.sources import record_task_source
    from pmo_agents.state_change_execution import accept_state_change_proposal

    if find_org(conn):
        raise SystemExit(f"{ORG_NAME} already exists. Use --reset to rebuild it.")
    today = today or date.today()
    now = datetime.now(timezone.utc)
    for who in members + ([owner] if owner else []):
        _account(conn, who)   # refuse unknown people before anything is saved

    org_id = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot, billing_exempt, automation_enabled) VALUES (%s, true, true, false) RETURNING id",
        (ORG_NAME,)).fetchone()["id"])
    for agent in ENTITLED_AGENTS:
        grant_entitlement(conn, org_id, agent)
    platform = _project(conn, org_id, PLATFORM, "Kevin Doyle", today + timedelta(days=26))
    portal = _project(conn, org_id, PORTAL, "Leo Park", today + timedelta(days=40))
    migration = _project(conn, org_id, MIGRATION, "Morgan Lee", today + timedelta(days=50))
    messages = []

    # 1 and 2. PLAT-412 slips two sprints; Portal's SSO launch waits on it; Tom promised Acme the earlier date.
    sprint_23, promised, sprint_25 = today + timedelta(days=8), today + timedelta(days=14), today + timedelta(days=22)
    sso = _task(conn, platform, "PLAT-412 SSO token service", sprint_23, "Priya Shah")
    launch = _task(conn, portal, "SSO login live", promised, "Leo Park")
    conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)", (launch, sso))
    record_task_source(conn, sso, "jira", "PLAT-412 · SSO token service", external_source="jira", external_id="PLAT-412",
                       fields=["due_date"], observed_values={"due_date": _iso(sprint_23)}, url=f"{LINK}/browse/PLAT-412")
    review = _message(conn, org_id, "meeting_transcript", "Platform sprint 23 review",
                      "Priya Shah: PLAT-412 isn't making Sprint 23. The identity provider edge cases are ugly. Honestly, Sprint 25.\n"
                      "Kevin Doyle: Does anyone downstream care?\nPriya Shah: Portal, maybe. It isn't linked to anything in their plan.\n"
                      "Kevin Doyle: Then move it to Sprint 25.", now - timedelta(days=9))
    slack = _message(conn, org_id, "slack", "Priya Shah",
                     "Realistically the SSO token service is 3 more weeks, maybe 4. The edge cases are worse than we scoped.",
                     now - timedelta(days=6))
    promise_text = (f"Confirming SSO will be live for your team by {promised:%B} {promised.day}, well ahead of your renewal. "
                    "(Sent to Acme's CIO; Acme renewal $420,000, closing in 25 days.)")
    promise = _message(conn, org_id, "gmail", "Tom Reilly", promise_text, now - timedelta(days=3), role="account_owner")
    messages += [review, slack, promise]
    record_claim(conn, org_id=org_id, project_id=portal, subject_type="project", subject_id=portal,
                 predicate="committed_delivery_date", value=_iso(promised),
                 evidence_refs=[{"source": "gmail", "message_id": promise, "excerpt": promise_text}])
    # The cross-project connection is confirmed by a person before the date decision, as in the product.
    refresh_execution_graph(conn, org_id)
    connection = conn.execute("SELECT id FROM state_change_proposals WHERE org_id = %s AND target_type = 'execution_relationship' "
                              "AND status = 'open' ORDER BY created_at, id LIMIT 1", (org_id,)).fetchone()
    if connection is None:
        raise SystemExit("The dependency between Platform API and Portal 2.0 was not discovered; nothing was saved.")
    accept_state_change_proposal(conn, org_id, str(connection["id"]), reviewed_by="Leo Park",
                                 review_reason="Portal's SSO launch waits on the token service.")
    _approve(conn, org_id, platform, sso, sprint_23, sprint_25, "Move PLAT-412 to Sprint 25 after the identity provider edge cases.",
             [{"message_id": review}, {"message_id": slack}], "Kevin Doyle")
    # Jira already shows the approved sprint, which makes item 2 the one that is already done.
    record_task_source(conn, sso, "jira", "PLAT-412 · SSO token service", external_source="jira", external_id="PLAT-412",
                       fields=["due_date"], observed_values={"due_date": _iso(sprint_25)}, url=f"{LINK}/browse/PLAT-412")

    # 3. The cutover rehearsal moves a week; the only reading of its Jira ticket is from before the move, and Jira is failing.
    planned, moved = today + timedelta(days=5), today + timedelta(days=12)
    rehearsal = _task(conn, migration, "DM-88 Cutover rehearsal", planned, "Morgan Lee")
    jira = _stale_jira(conn, org_id, migration, now)
    # As a real sync records it: the reading names the connection it came from, so its freshness can be checked.
    record_task_source(conn, rehearsal, "jira", "DM-88 · Cutover rehearsal", external_source=jira, external_id="DM-88",
                       fields=["due_date"], observed_values={"due_date": _iso(planned)}, url=f"{LINK}/browse/DM-88")
    conn.execute("UPDATE task_sources SET observed_at = %s WHERE task_id = %s", (now - timedelta(days=8), rehearsal))
    vendor = _message(conn, org_id, "email", "Morgan Lee",
                      "The vendor needs another week to prepare the test environment. Moving the cutover rehearsal out a week.",
                      now - timedelta(days=4))
    messages.append(vendor)
    _approve(conn, org_id, migration, rehearsal, planned, moved, "The vendor needs another week to prepare the test environment.",
             [{"message_id": vendor}], "Morgan Lee")

    people = add_members(conn, org_id, members, owner)
    refresh_decision_impacts(conn, org_id)
    _mark_triaged(conn, org_id, messages, now)
    return {"org_id": org_id, "projects": {PLATFORM: platform, PORTAL: portal, MIGRATION: migration},
            "tasks": {"sso": sso, "launch": launch, "rehearsal": rehearsal}, "members": people}


def add_proposal(conn, org_id: str, today: date | None = None) -> str:
    """One pending date change, for testing Approve from the card after the walkthrough (not part of the three items)."""
    from pmo_agents.state_change_proposals import create_state_change_proposal
    today = today or date.today()
    portal = conn.execute("SELECT id FROM projects WHERE org_id = %s AND project_name = %s", (org_id, PORTAL)).fetchone()["id"]
    note = _message(conn, org_id, "email", "Leo Park",
                    "Portal 2.0 launch can't happen before SSO is live. Proposing to move the Portal target out two weeks.",
                    datetime.now(timezone.utc))
    _mark_triaged(conn, org_id, [note], datetime.now(timezone.utc))
    current = conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (portal,)).fetchone()["target_completion_date"]
    return str(create_state_change_proposal(
        conn, org_id=org_id, project_id=str(portal), target_type="project", field_name="target_completion_date",
        current_value=current, proposed_value=_iso(today + timedelta(days=54)),
        rationale="Portal can't launch before SSO is live.", evidence_refs=[{"message_id": note}]))


def today_as(conn, org_id: str, user_id: str) -> dict:
    """Today exactly as an assistant reads it for this person."""
    from pmo_agents import mcp_server
    return mcp_server.what_needs_attention(conn, org_id, user_id)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # headlines contain arrows; Windows consoles default to cp1252
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--member", action="append", default=[], help="existing account to add as a project manager")
    parser.add_argument("--owner", help="existing account to make the organization's Owner")
    parser.add_argument("--reset", action="store_true", help="delete and rebuild the walkthrough organization")
    parser.add_argument("--with-proposal", action="store_true", help="add one pending date change for testing Approve")
    parser.add_argument("--check", action="store_true", help="print Today as the first member sees it")
    parser.add_argument("--allow-production", action="store_true", help="required to run with APP_ENV=production")
    args = parser.parse_args(argv)

    from pmo_agents.config import settings
    from pmo_agents.db import get_conn
    if settings.app_env == "production" and not args.allow_production:
        print("Refusing to run: APP_ENV is production. Pass --allow-production once the walkthrough is agreed.")
        return 2
    with get_conn() as conn:
        with conn.transaction():
            org_id = find_org(conn)
            if args.reset:
                reset(conn)
                org_id = None
            if org_id is None and (args.member or args.owner or args.reset):
                org_id = seed(conn, args.member, args.owner)["org_id"]
                print(f"Created {ORG_NAME}: {org_id}")
            elif org_id and (args.member or args.owner):
                added = add_members(conn, org_id, args.member, args.owner)
                print(f"Added {len(added)} project manager(s)" + (" and the Owner" if args.owner else "") + f" to {ORG_NAME}.")
            if org_id is None:
                print(f"{ORG_NAME} does not exist yet. Run with --member <email> to create it.")
                return 1
            if args.with_proposal:
                print("Added a pending Portal 2.0 date change:", add_proposal(conn, org_id))
        if args.check:
            first = conn.execute("SELECT user_id FROM user_orgs WHERE org_id = %s ORDER BY is_owner, user_id LIMIT 1",
                                 (org_id,)).fetchone()
            if first is None:
                print("No members yet.")
                return 1
            today = today_as(conn, org_id, str(first["user_id"]))
            for item in today["items"]:
                print(f"- [{item['severity']}] {item['headline']}\n    why: {item['why']}\n    next: {item['next_step']}")
            print("Sources:", today["source_health"]["warning"] or "all current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
