"""Accepting a state_change_proposal applies it through one typed execution path -- or refuses and
leaves it open. Proposal shapes the executor does not know are accepted as a recorded judgment only."""

import pytest

from pmo_agents.risk_agent.tools import close_stale_issues, close_stale_risks
from pmo_agents.state_change_execution import (
    InvalidProposalError, StaleProposalError, accept_state_change_proposal,
)
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_task

EVIDENCE = [{"type": "meeting_transcript", "meeting_title": "Atlas sync", "excerpt": "the mapping is finished"}]


@pytest.fixture()
def project_id(pg_conn, org_id):
    return seed_project(pg_conn, org_id, "Atlas")


def _propose(conn, org_id, project_id, **kwargs):
    defaults = {"rationale": "because", "evidence_refs": EVIDENCE}
    return create_state_change_proposal(conn, org_id=org_id, project_id=project_id, **{**defaults, **kwargs})


def _status(conn, proposal_id):
    return conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal_id,)).fetchone()["status"]


def test_accepting_a_task_field_change_applies_it_and_records_it_in_task_history(pg_conn, org_id, project_id):
    task_id = seed_task(pg_conn, project_id, "Data mapping", status="in_progress")
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", target_id=task_id,
                           field_name="status", current_value="in_progress", proposed_value="done")

    result = accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat@x.com")

    assert result == {"applied": True, "task_id": task_id}
    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "done"
    assert _status(pg_conn, proposal_id) == "accepted"
    log = pg_conn.execute("SELECT * FROM task_update_log WHERE task_id = %s", (task_id,)).fetchone()
    assert (log["status"], log["previous_value"], log["new_value"], log["reviewed_by"]) == (
        "approved", "in_progress", "done", "pat@x.com",
    )
    assert "the mapping is finished" in log["rationale"]


def test_a_date_change_is_parsed_into_the_date_column(pg_conn, org_id, project_id):
    task_id = seed_task(pg_conn, project_id, "Cutover")
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", target_id=task_id,
                           field_name="due_date", current_value=None, proposed_value="2026-10-02")

    accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")

    assert str(pg_conn.execute("SELECT due_date FROM tasks WHERE id = %s", (task_id,)).fetchone()["due_date"]) == "2026-10-02"


def test_a_task_that_changed_since_the_proposal_is_not_overwritten_and_the_proposal_stays_open(pg_conn, org_id, project_id):
    task_id = seed_task(pg_conn, project_id, "Data mapping", status="blocked")  # someone moved it meanwhile
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", target_id=task_id,
                           field_name="status", current_value="in_progress", proposed_value="done")

    with pytest.raises(StaleProposalError):
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")

    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "blocked"
    assert _status(pg_conn, proposal_id) == "open"
    assert pg_conn.execute("SELECT count(*) AS n FROM task_update_log").fetchone()["n"] == 0


def test_an_invalid_status_value_is_refused(pg_conn, org_id, project_id):
    task_id = seed_task(pg_conn, project_id, "Data mapping", status="in_progress")
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", target_id=task_id,
                           field_name="status", current_value="in_progress", proposed_value="completed")

    with pytest.raises(InvalidProposalError):
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    assert _status(pg_conn, proposal_id) == "open"


def test_a_task_in_another_project_is_never_touched(pg_conn, org_id, project_id):
    other = seed_project(pg_conn, org_id, "Other")
    task_id = seed_task(pg_conn, other, "Not yours", status="in_progress")
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", target_id=task_id,
                           field_name="status", current_value="in_progress", proposed_value="done")

    with pytest.raises(InvalidProposalError):
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "in_progress"


def test_accepting_a_new_task_creates_it(pg_conn, org_id, project_id):
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", field_name="create",
                           proposed_value={"title": "Send plan", "owner": "Priya", "due_date": "2026-10-02"})

    result = accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")

    task = pg_conn.execute("SELECT * FROM tasks WHERE id = %s", (result["task_id"],)).fetchone()
    assert (task["title"], task["owner"], str(task["due_date"])) == ("Send plan", "Priya", "2026-10-02")


def test_an_accepted_risk_opens_in_the_register_and_detector_silence_leaves_it_active(pg_conn, org_id, project_id):
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="risk", field_name="create",
                           proposed_value={"description": "Env may slip", "severity": "medium", "category": "meeting"})

    result = accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    close_stale_risks(pg_conn, project_id, set())  # what Risk Agent does at the end of every scan

    risk = pg_conn.execute("SELECT * FROM risk_register WHERE id = %s", (result["risk_id"],)).fetchone()
    assert risk["risk_key"] == f"proposal:{proposal_id}"
    assert (risk["still_open"], risk["lifecycle_status"], risk["severity"]) == (True, "active", "medium")
    assert risk["evidence"] == EVIDENCE


def test_an_accepted_issue_is_not_auto_resolved_by_the_next_scan(pg_conn, org_id, project_id):
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="issue", field_name="create",
                           proposed_value={"description": "Vendor late", "severity": "high"})

    result = accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    close_stale_issues(pg_conn, project_id, set())

    issue = pg_conn.execute("SELECT * FROM issue_log WHERE id = %s", (result["issue_id"],)).fetchone()
    assert (issue["issue_key"], issue["status"]) == (f"proposal:{proposal_id}", "open")


def test_detector_silence_still_affects_detector_owned_risks_and_issues(pg_conn, org_id, project_id):
    """The exclusion is only for proposal-created rows; detector rows keep their existing behavior."""
    pg_conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, severity, lifecycle_status) VALUES (%s, 'dep:1', 'low', 'active')",
        (project_id,),
    )
    pg_conn.execute(
        "INSERT INTO issue_log (project_id, issue_key, severity, status) VALUES (%s, 'late:1', 'low', 'open')",
        (project_id,),
    )

    assert close_stale_risks(pg_conn, project_id, set()) == 1
    assert close_stale_issues(pg_conn, project_id, set()) == 1


def test_an_unknown_proposal_shape_is_accepted_as_a_judgment_only(pg_conn, org_id, project_id):
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="milestone", field_name="target_date",
                           proposed_value="2026-12-01")

    assert accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat") == {"applied": False}
    assert _status(pg_conn, proposal_id) == "accepted"


def test_a_proposal_from_another_org_or_already_reviewed_cannot_be_accepted(pg_conn, org_id, project_id):
    other_org = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    proposal_id = _propose(pg_conn, org_id, project_id, target_type="task", field_name="create",
                           proposed_value={"title": "T"})

    with pytest.raises(ValueError):
        accept_state_change_proposal(pg_conn, other_org, proposal_id, reviewed_by="pat")
    accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    with pytest.raises(ValueError):
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    assert pg_conn.execute("SELECT count(*) AS n FROM tasks WHERE project_id = %s", (project_id,)).fetchone()["n"] == 1
