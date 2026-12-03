"""A project manager's own email, chats and meetings stay theirs; the project facts they accept from
them reach the rest of the organization (decided 2026-10-12, source_access.release_own_evidence)."""

import json

import pytest

from pmo_agents.source_access import ACCEPTED_FROM_OWN_SOURCES, evidence_is_org_readable, release_own_evidence
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_task

SECRET = "Vendor told me privately they slip two weeks"


def _user(conn, org_id, email):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (uid, org_id))
    return uid


def _message(conn, org_id, owner=None):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'email', 'vendor@x.com', %s, %s, %s) RETURNING id",
        (org_id, SECRET, owner is not None, owner)).fetchone()["id"])


@pytest.fixture()
def people(pg_conn, org_id):
    return {"pm": _user(pg_conn, org_id, "pm@x.com"), "leader": _user(pg_conn, org_id, "lead@x.com")}


def _risk_proposal(conn, org_id, project_id, refs):
    return create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="risk", field_name="create",
        proposed_value={"description": "Vendor delivery is at risk", "severity": "high"},
        rationale="Delivery slip reported", evidence_refs=refs)


def test_a_risk_the_pm_accepts_from_their_own_email_is_visible_to_everyone(pg_conn, org_id, people):
    project = seed_project(pg_conn, org_id, "Atlas")
    mid = _message(pg_conn, org_id, owner=people["pm"])
    refs = [{"message_id": mid, "excerpt": SECRET}]
    assert not evidence_is_org_readable(pg_conn, org_id, refs)

    proposal = _risk_proposal(pg_conn, org_id, project, refs)
    result = accept_state_change_proposal(pg_conn, org_id, proposal, reviewed_by="pm@x.com",
                                          accepted_by_user_id=people["pm"])

    risk = pg_conn.execute("SELECT risk_description, evidence FROM risk_register WHERE id = %s",
                           (result["risk_id"],)).fetchone()
    assert risk["risk_description"] == "Vendor delivery is at risk"
    assert evidence_is_org_readable(pg_conn, org_id, risk["evidence"])
    assert SECRET not in json.dumps(risk["evidence"]) and mid not in json.dumps(risk["evidence"])
    assert risk["evidence"] == [{"kind": ACCEPTED_FROM_OWN_SOURCES, "accepted_by": people["pm"], "proposal_id": proposal}]
    # The PM can still reach the source through their accepted suggestion; nobody else can read it.
    assert pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id = %s",
                           (proposal,)).fetchone()["evidence_refs"] == refs


def test_only_the_accepters_own_sources_are_released(pg_conn, org_id, people):
    theirs = _message(pg_conn, org_id, owner=people["leader"])
    shared = _message(pg_conn, org_id)
    refs = [{"message_id": theirs}, {"message_id": shared, "excerpt": "shared"}]
    released = release_own_evidence(pg_conn, org_id, refs, people["pm"])
    assert released == refs   # someone else's personal source keeps its privacy
    assert not evidence_is_org_readable(pg_conn, org_id, released)


def test_without_knowing_who_accepted_nothing_is_released(pg_conn, org_id, people):
    project = seed_project(pg_conn, org_id, "Atlas")
    mid = _message(pg_conn, org_id, owner=people["pm"])
    proposal = _risk_proposal(pg_conn, org_id, project, [{"message_id": mid}])
    result = accept_state_change_proposal(pg_conn, org_id, proposal, reviewed_by="pm@x.com")
    evidence = pg_conn.execute("SELECT evidence FROM risk_register WHERE id = %s", (result["risk_id"],)).fetchone()["evidence"]
    assert not evidence_is_org_readable(pg_conn, org_id, evidence)


def test_task_history_never_quotes_a_private_source(pg_conn, org_id, people):
    project = seed_project(pg_conn, org_id, "Atlas")
    task = seed_task(pg_conn, project, "Cutover", status="in_progress")
    mid = _message(pg_conn, org_id, owner=people["pm"])
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project, target_type="task", target_id=task, field_name="status",
        current_value="in_progress", proposed_value="blocked", rationale="Blocked on the vendor",
        evidence_refs=[{"message_id": mid, "excerpt": SECRET}])
    accept_state_change_proposal(pg_conn, org_id, proposal, reviewed_by="pm@x.com", accepted_by_user_id=people["pm"])
    log = pg_conn.execute("SELECT rationale FROM task_update_log WHERE task_id = %s", (task,)).fetchone()
    assert log["rationale"] == "Blocked on the vendor" and SECRET not in log["rationale"]
