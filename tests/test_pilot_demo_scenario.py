"""The pilot demonstration, end to end through the assistant's tools (fictional two-project scenario).

Maps to the ten criteria of a pilot launch plan. Criteria 1 (spotting the changed date in a transcript) is the
assistant's own reading, and 6 (requiring a human decision) is a property of the product: this test covers the eight that
Ondatrace itself must get right, deterministically and without any model call.

 2. Identify the conflicting approved schedule        -> proposed_change shows current (approved) vs proposed date
 3. Find the linked downstream project                -> downstream_impact
 4. Distinguish a tentative date from an approved one -> the live date stays approved until a person decides
 5. Record the proposal without changing project state
 6. Require an authorized human decision              -> no tool decides; the person accepts it in Ondatrace
 7. Persist the approved decision with its evidence
 8. Recover it in a new conversation                  -> a second PM, fresh server
 9. Warn when a required connector is stale           -> source_health
10. Keep restricted evidence from an unauthorized PM
"""
import asyncio
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents.mcp_server import build_server
from pmo_agents.project_members import set_project_member
from pmo_agents.state_change_execution import accept_state_change_proposal

APPROVED, TENTATIVE = "2027-05-01", "2027-05-15"
TRANSCRIPT = "Vendor lead: validation will finish May 15 instead of May 1."


def _user(conn, org, email, portfolio=True):
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, %s)", (user, org, portfolio))
    return user


@pytest.fixture
def world(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))
    a = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, 'Clinical Platform Integration', 'finalized', %s) RETURNING id", (org_id, APPROVED)).fetchone()["id"])
    b = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, 'Customer Deployment Rollout', 'finalized', '2027-05-10') RETURNING id", (org_id,)).fetchone()["id"])
    pg_conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, 'Readiness review', '2027-05-08', 'planned')", (b,))
    pg_conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description, confidence) "
                    "VALUES (%s, %s, %s, 'dependency', 'Readiness waits on vendor validation.', 1.0)", (org_id, a, b))
    connector = str(pg_conn.execute("INSERT INTO org_connectors (org_id, project_id, connector_type, category, enabled) VALUES (%s, %s, 'jira', 'ppm', true) RETURNING id", (org_id, a)).fetchone()["id"])
    at = datetime.now(timezone.utc) - timedelta(hours=5)
    pg_conn.execute("INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) VALUES ('connector_sync', %s, %s, 'succeeded', %s, %s, '{}'::jsonb)", (connector, org_id, at, at))
    message = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'meeting_transcript', 'Vendor lead', %s) RETURNING id", (org_id, TRANSCRIPT)).fetchone()["id"])
    return {"a": a, "b": b, "message": message}


@pytest.fixture
def conversation(pg_conn):
    """Each call builds a fresh server: a new Claude conversation shares nothing but Ondatrace's saved records."""
    @contextmanager
    def connect():
        yield pg_conn

    def start(org, member, scopes=("read", "suggest")):
        server = build_server(connect=connect, identity=lambda: (org, member, frozenset(scopes)))
        return lambda tool, **arguments: json.loads(asyncio.run(server.call_tool(tool, arguments)).content[0].text)
    return start


def test_the_pilot_scenario(pg_conn, org_id, member_id, world, conversation):
    pm_one = conversation(org_id, member_id)

    # 5 + 2 + 3: record the proposal; the assistant is shown the approved date, the proposed one and what depends on it.
    proposed = pm_one("propose_change", project="Clinical Platform Integration", field="target_completion_date",
                      new_value=TENTATIVE, reason="The vendor lead said validation now finishes May 15.")
    assert proposed["proposed"] is True and "Nothing has changed yet" in proposed["note"]
    impact = proposed["downstream_impact"]
    assert (impact["current_date"], impact["proposed_date"]) == (APPROVED, TENTATIVE)
    (downstream,) = impact["possible_conflicts"]
    assert downstream["project"] == "Customer Deployment Rollout" and downstream["effect"] == "newly_squeezed"
    assert [m["milestone"] for m in downstream["milestones"]] == ["Readiness review"]

    # 4 + 5: the tentative date is only a proposal; the approved dates have not moved and nothing was decided.
    live = pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (world["a"],)).fetchone()["target_completion_date"]
    assert str(live) == APPROVED
    assert pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposed["proposal_id"],)).fetchone()["status"] == "open"
    assert pg_conn.execute("SELECT count(*) AS n FROM decision_records").fetchone()["n"] == 0
    shown = pm_one("get_attention_item", item_type="proposal", item_id=proposed["proposal_id"])
    assert shown["downstream_impact"]["possible_conflicts"] and shown["status"] == "open"

    # 6: nothing the assistant can call decides it.
    # The card's own Decide button (visibility app, separate permission, off by default) is hidden from the model.
    names = {t.name for t in asyncio.run(build_server(connect=None, identity=lambda: (org_id, member_id, frozenset())).list_tools())
             if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]}
    assert not [n for n in names if any(w in n for w in ("approve", "accept", "reject", "decide"))]

    # 9: the connector behind this project is stale, and the answer says so rather than implying a complete picture.
    status = pm_one("get_project_status", project="Clinical Platform Integration")
    assert status["source_health"]["evidence_complete"] is False
    assert status["source_health"]["sources_needing_attention"][0]["state"] == "stale"

    # 6 + 7: an authorized person approves in Ondatrace, citing the meeting; the decision keeps its evidence.
    pg_conn.execute("UPDATE state_change_proposals SET evidence_refs = %s::jsonb WHERE id = %s",
                    (json.dumps([{"source": "meeting_transcript", "message_id": world["message"]}]), proposed["proposal_id"]))
    assert accept_state_change_proposal(pg_conn, org_id, proposed["proposal_id"], reviewed_by="Priya Shah",
                                        review_reason="Vendor confirmed.", accepted_by_user_id=member_id)["applied"]

    # 8: another PM, in a new conversation, recovers the approved date, who decided, and the original evidence.
    pm_two_id = _user(pg_conn, org_id, "second.pm@example.com")
    pm_two = conversation(org_id, pm_two_id, scopes=("read",))
    (decision,) = pm_two("get_decision_history", project="Clinical Platform Integration")["decisions"]
    assert decision["approved_change"] == {"applies_to": "project", "field": "target completion date", "from": APPROVED, "to": TENTATIVE}
    assert decision["decided_by"] == "Priya Shah" and decision["project"] == "Clinical Platform Integration"
    evidence = pm_two("get_attention_item", item_type="decision", item_id=decision["item_id"])["evidence"]
    assert [e["quoted_source_data"] for e in evidence] == [TRANSCRIPT]

    # 10: a PM who is not on either project learns none of this, and cannot tell the projects exist.
    outsider_id = _user(pg_conn, org_id, "pm.elsewhere@example.com", portfolio=False)
    other = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Unrelated Work', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    set_project_member(pg_conn, org_id, other, outsider_id, "manager")
    outsider = conversation(org_id, outsider_id, scopes=("read",))
    assert outsider("get_decision_history")["decisions"] == []
    missing = outsider("get_project_status", project="No Such Project Anywhere")
    assert outsider("get_project_status", project="Clinical Platform Integration") == missing
    everything_they_can_read = json.dumps([outsider("what_needs_attention"), outsider("list_projects"), outsider("get_source_health")])
    assert TRANSCRIPT not in everything_they_can_read and "Clinical Platform" not in everything_they_can_read
