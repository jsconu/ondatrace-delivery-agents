import json

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.portfolio_intelligence.decision_outcomes import record_outcome, start_outcome_tracking
from pmo_agents.state_change_proposals import create_state_change_proposal


def _project(conn, org_id, name):
    return str(
        conn.execute(
            "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
            (org_id, name),
        ).fetchone()["id"]
    )


def test_cross_project_relationship_propagates_source_risk(pg_conn, org_id):
    source = _project(pg_conn, org_id, "API Program")
    target = _project(pg_conn, org_id, "Customer Launch")
    pg_conn.execute(
        """
        INSERT INTO project_relationships (
          org_id, source_project_id, target_project_id, relationship_type, description, confidence
        ) VALUES (%s, %s, %s, 'dependency', 'Launch testing waits on the API.', 1.0)
        """,
        (org_id, source, target),
    )
    pg_conn.execute(
        """
        INSERT INTO risk_register (
          project_id, risk_key, risk_description, category, severity, first_detected_date,
          still_open, suggested_action
        ) VALUES (%s, 'api-slip', 'API delivery may slip five days.', 'schedule', 'high',
                  CURRENT_DATE, true, 'Confirm the delivery commitment.')
        """,
        (source,),
    )

    count = refresh_cross_project_findings(pg_conn, org_id)

    assert count == 1
    row = pg_conn.execute(
        "SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact'",
        (org_id,),
    ).fetchone()
    assert "API Program" in row["headline"]
    assert "Customer Launch" in row["headline"]
    assert set(row["affected_project_ids"]) == {source, target}


def test_conflicting_proposals_become_attention_item(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id, "Launch")
    create_state_change_proposal(
        pg_conn,
        org_id=org_id,
        project_id=project_id,
        target_type="project",
        field_name="target_completion_date",
        proposed_value="2026-10-10",
        rationale="Jira milestone moved.",
        evidence_refs=[{"source": "jira"}],
    )
    create_state_change_proposal(
        pg_conn,
        org_id=org_id,
        project_id=project_id,
        target_type="project",
        field_name="target_completion_date",
        proposed_value="2026-10-17",
        rationale="Sponsor email named a later date.",
        evidence_refs=[{"source": "email"}],
    )

    assert detect_proposal_contradictions(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1

    queue = AttentionView(pg_conn, org_id, member_id).queue()
    contradiction = next(item for item in queue if item["kind"] == "contradiction")
    assert contradiction["decision_needed"] is True
    assert contradiction["headline"] == "Conflicting target completion date for Launch"
    assert contradiction["why"].startswith("Jira says Oct 10, 2026; an email says Oct 17, 2026.")


def test_contradictions_promoted_with_the_old_wording_read_in_plain_language(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id, "Launch")
    for value in ("2026-10-10", "2026-10-17"):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="x", evidence_refs=[],
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    pg_conn.execute(
        "UPDATE portfolio_findings SET headline = %s WHERE org_id = %s AND finding_type = 'contradiction'",
        (f"Conflicting project.target completion date: {project_id}", org_id),
    )

    contradiction = next(i for i in AttentionView(pg_conn, org_id, member_id).queue() if i["kind"] == "contradiction")
    assert contradiction["headline"] == "Conflicting target completion date for Launch"
    assert project_id not in contradiction["why"]


def test_decision_outcome_closes_recommendation_loop(pg_conn, org_id):
    project_id = _project(pg_conn, org_id, "Migration")
    decision_id = str(
        pg_conn.execute(
            """
            INSERT INTO decision_records (
              org_id, project_id, decision_text, status, decided_at, rationale
            ) VALUES (%s, %s, 'Move launch one week', 'active', now(), 'Protect regression testing')
            RETURNING id
            """,
            (org_id, project_id),
        ).fetchone()["id"]
    )

    start_outcome_tracking(pg_conn, decision_id, {"goal": "Restore regression test window"})
    updated = record_outcome(
        pg_conn,
        decision_id,
        outcome_status="achieved",
        summary="Testing recovered the planned five-day window.",
        evidence=[{"source": "schedule"}],
    )

    assert updated["outcome_status"] == "achieved"
    assert updated["outcome_summary"].startswith("Testing recovered")
    assert updated["outcome_evidence"] == [{"source": "schedule"}]


def test_projects_list_summary_counts_the_same_items_as_today(pg_conn, org_id, member_id):
    launch = _project(pg_conn, org_id, "Launch")
    quiet = _project(pg_conn, org_id, "Quiet")
    for value in ("2026-10-10", "2026-10-17"):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=launch, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="x", evidence_refs=[],
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)

    summary = AttentionView(pg_conn, org_id, member_id).summary_by_project()

    # The contradiction plus the two proposals behind it, and the contradiction needs a decision.
    assert summary[launch] == {"count": 3, "decision_needed": True, "severity": "high"}
    assert quiet not in summary
