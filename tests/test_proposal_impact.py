"""PMO-01: what a pending date change would squeeze downstream (pmo_agents/proposal_impact.py).

The scenario is the pilot demonstration: Project A's vendor validation is approved for May 1, a meeting says May 15, and
Project B's readiness work is planned for before then. Fictional data throughout."""
import asyncio
import json
from contextlib import contextmanager

import pytest

from pmo_agents import proposal_impact
from pmo_agents.mcp_server import build_server
from pmo_agents.project_members import set_project_member
from pmo_agents.state_change_proposals import create_state_change_proposal

APPROVED, MEETING = "2027-05-01", "2027-05-15"


def _project(conn, org, name, target=None):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, %s, 'finalized', %s) RETURNING id",
        (org, name, target)).fetchone()["id"])


def _link(conn, org, source, target, kind="dependency", evidence=None):
    return str(conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description, "
        "confidence, evidence_refs) VALUES (%s, %s, %s, %s, 'Readiness waits on validation.', 1.0, %s::jsonb) RETURNING id",
        (org, source, target, kind, json.dumps(evidence or []))).fetchone()["id"])


def _milestone(conn, project, name, when, status="planned"):
    conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, %s, %s, %s)",
                 (project, name, when, status))


def _propose(conn, org, project, new=MEETING, current=APPROVED, field="target_completion_date"):
    return create_state_change_proposal(
        conn, org_id=org, project_id=project, target_type="project", field_name=field, proposed_value=new,
        current_value=current, rationale="Meeting said vendor validation finishes later.")


def _user(conn, org, email, portfolio=True):
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, %s)", (user, org, portfolio))
    return user


@pytest.fixture
def scenario(pg_conn, org_id, member_id):
    a = _project(pg_conn, org_id, "Clinical Platform Integration", APPROVED)
    b = _project(pg_conn, org_id, "Customer Deployment Rollout", "2027-05-10")
    unrelated = _project(pg_conn, org_id, "Office Move", "2027-05-05")
    _link(pg_conn, org_id, a, b)
    _milestone(pg_conn, b, "Readiness review", "2027-05-08")
    _milestone(pg_conn, b, "Go-live", "2027-06-30")
    _milestone(pg_conn, b, "Already finished work", "2027-05-05", status="done")
    return {"a": a, "b": b, "unrelated": unrelated, "proposal": _propose(pg_conn, org_id, a)}


def test_the_demo_scenario_finds_the_downstream_project_and_what_it_squeezes(pg_conn, org_id, member_id, scenario):
    result = proposal_impact.preview(pg_conn, org_id, member_id, scenario["proposal"])

    assert (result["current_date"], result["proposed_date"]) == (APPROVED, MEETING)  # approved vs proposed stay distinct
    (hit,) = result["possible_conflicts"]
    assert hit["project"] == "Customer Deployment Rollout" and hit["link_type"] == "dependency"
    assert hit["effect"] == "newly_squeezed" and hit["days_after"] == 5 and hit["target_completion_date"] == "2027-05-10"
    assert [(m["milestone"], m["days_after"]) for m in hit["milestones"]] == [("Readiness review", 7)]  # not Go-live, not the finished one
    assert result["downstream_projects_checked"] == 1
    assert "Office Move" not in json.dumps(result) and "Nothing has been changed" in result["note"]


def test_previewing_changes_nothing(pg_conn, org_id, member_id, scenario):
    proposal_impact.preview(pg_conn, org_id, member_id, scenario["proposal"])
    assert str(pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (scenario["a"],)).fetchone()["target_completion_date"]) == APPROVED
    assert str(pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (scenario["b"],)).fetchone()["target_completion_date"]) == "2027-05-10"
    assert pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (scenario["proposal"],)).fetchone()["status"] == "open"


def test_a_change_that_does_not_squeeze_anything_reports_no_conflict(pg_conn, org_id, member_id, scenario):
    earlier = _propose(pg_conn, org_id, scenario["a"], new="2027-04-20")
    assert proposal_impact.preview(pg_conn, org_id, member_id, earlier)["possible_conflicts"] == []
    small = _propose(pg_conn, org_id, scenario["a"], new="2027-05-06")  # still before downstream's 5/8 milestone and 5/10 target
    assert proposal_impact.preview(pg_conn, org_id, member_id, small)["possible_conflicts"] == []


def test_a_downstream_date_that_was_already_behind_is_reported_as_slipping_further(pg_conn, org_id, member_id, scenario):
    late = _propose(pg_conn, org_id, scenario["a"], new="2027-05-20", current="2027-05-12")  # downstream target 5/10 was already before 5/12
    (hit,) = proposal_impact.preview(pg_conn, org_id, member_id, late)["possible_conflicts"]
    assert hit["effect"] == "already_behind_and_slipping" and hit["days_after"] == 10


def test_only_timing_links_count_and_chains_are_followed_without_looping(pg_conn, org_id, member_id, scenario):
    shared = _project(pg_conn, org_id, "Shared Team Project", "2027-05-02")
    _link(pg_conn, org_id, scenario["a"], shared, kind="shared_resource")  # same people, not a date dependency
    chained = _project(pg_conn, org_id, "Training Rollout", "2027-05-12")
    _link(pg_conn, org_id, scenario["b"], chained, kind="sequence")
    _link(pg_conn, org_id, chained, scenario["a"])  # a cycle back to the start
    result = proposal_impact.preview(pg_conn, org_id, member_id, scenario["proposal"])

    names = {h["project"]: h for h in result["possible_conflicts"]}
    assert set(names) == {"Customer Deployment Rollout", "Training Rollout"}
    assert names["Training Rollout"]["connections"] == 2
    assert names["Training Rollout"]["path"] == ["Clinical Platform Integration", "Customer Deployment Rollout", "Training Rollout"]


@pytest.mark.parametrize("change", ["accepted", "rejected", "deferred"])
def test_only_open_proposals_are_previewed(pg_conn, org_id, member_id, scenario, change):
    pg_conn.execute("UPDATE state_change_proposals SET status = %s WHERE id = %s", (change, scenario["proposal"]))
    assert proposal_impact.preview(pg_conn, org_id, member_id, scenario["proposal"]) is None


def test_other_fields_other_organizations_and_unknown_ids_have_no_preview(pg_conn, org_id, member_id, scenario):
    owner = _propose(pg_conn, org_id, scenario["a"], new="Pat", current="Sam", field="owner")
    assert proposal_impact.preview(pg_conn, org_id, member_id, owner) is None
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    assert proposal_impact.preview(pg_conn, other, member_id, scenario["proposal"]) is None
    assert proposal_impact.preview(pg_conn, org_id, member_id, "00000000-0000-4000-8000-000000000000") is None


def test_a_project_manager_only_hears_about_projects_they_can_see(pg_conn, org_id, scenario):
    only_a = _user(pg_conn, org_id, "a@example.com", portfolio=False)
    both = _user(pg_conn, org_id, "ab@example.com", portfolio=False)
    set_project_member(pg_conn, org_id, scenario["a"], only_a, "manager")
    set_project_member(pg_conn, org_id, scenario["a"], both, "manager")
    set_project_member(pg_conn, org_id, scenario["b"], both, "member")

    hidden = proposal_impact.preview(pg_conn, org_id, only_a, scenario["proposal"])
    assert hidden["possible_conflicts"] == [] and hidden["downstream_projects_checked"] == 0
    assert "Customer Deployment" not in json.dumps(hidden)  # no name, and no count that would hint at it
    assert len(proposal_impact.preview(pg_conn, org_id, both, scenario["proposal"])["possible_conflicts"]) == 1


def test_a_hidden_project_in_the_middle_of_a_chain_hides_everything_behind_it(pg_conn, org_id, scenario):
    far = _project(pg_conn, org_id, "Far Downstream", "2027-05-11")
    _link(pg_conn, org_id, scenario["b"], far)
    manager = _user(pg_conn, org_id, "ad@example.com", portfolio=False)
    set_project_member(pg_conn, org_id, scenario["a"], manager, "manager")
    set_project_member(pg_conn, org_id, far, manager, "member")  # on A and the far project, but not the one between them
    assert proposal_impact.preview(pg_conn, org_id, manager, scenario["proposal"])["possible_conflicts"] == []


def test_a_link_resting_on_someone_elses_private_source_is_not_shown_to_others(pg_conn, org_id, member_id):
    owner = _user(pg_conn, org_id, "owner@example.com")
    message = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'chat', 'x', 'B waits on A.', true, %s) RETURNING id", (org_id, owner)).fetchone()["id"])
    a, b = _project(pg_conn, org_id, "A", APPROVED), _project(pg_conn, org_id, "B", "2027-05-10")
    _link(pg_conn, org_id, a, b, evidence=[{"source": "chat", "message_id": message}])
    proposal = _propose(pg_conn, org_id, a)

    assert len(proposal_impact.preview(pg_conn, org_id, owner, proposal)["possible_conflicts"]) == 1
    assert proposal_impact.preview(pg_conn, org_id, member_id, proposal)["possible_conflicts"] == []


# --- through the assistant's tools ---------------------------------------------------------------------------

@pytest.fixture
def server_for(pg_conn):
    @contextmanager
    def connect():
        yield pg_conn

    def make(org, member):
        return build_server(connect=connect, identity=lambda: (org, member, frozenset({"read", "suggest"})))
    return make


def call(server, tool, arguments):
    return json.loads(asyncio.run(server.call_tool(tool, arguments)).content[0].text)


def test_proposing_the_slipped_date_tells_the_assistant_what_it_affects(pg_conn, org_id, member_id, scenario, server_for):
    pg_conn.execute("DELETE FROM state_change_proposals")
    result = call(server_for(org_id, member_id), "propose_change", {
        "project": "Clinical Platform Integration", "field": "target_completion_date", "new_value": MEETING,
        "reason": "The vendor said validation now finishes May 15."})
    assert result["proposed"] is True
    assert [h["project"] for h in result["downstream_impact"]["possible_conflicts"]] == ["Customer Deployment Rollout"]
    assert "Nothing has changed yet" in result["note"]

    detail = call(server_for(org_id, member_id), "get_attention_item", {"item_type": "proposal", "item_id": result["proposal_id"]})
    assert detail["downstream_impact"]["possible_conflicts"][0]["effect"] == "newly_squeezed"
    assert detail["downstream_impact"]["current_date"] == APPROVED


def test_a_proposal_with_nothing_downstream_has_no_impact_section(pg_conn, org_id, member_id, server_for):
    alone = _project(pg_conn, org_id, "Standalone", "2027-06-01")
    result = call(server_for(org_id, member_id), "propose_change", {
        "project": "Standalone", "field": "target_completion_date", "new_value": "2027-07-01", "reason": "Slipped."})
    assert result["proposed"] and "downstream_impact" not in result
    assert alone
