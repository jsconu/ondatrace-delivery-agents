import json

from pmo_agents.decisions import create_decision
from pmo_agents.portfolio_intelligence.decision_history import list_visible_decisions
from tests.test_execution_graph import project
from tests.test_semantic_claims import message


def test_decision_history_shows_sources_outcomes_and_follow_through_counts(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Customer Launch')
    source = message(pg_conn, org_id, 'Approved the revised launch date.')
    decision_id = create_decision(
        pg_conn, org_id=org_id, project_id=pid, decision_text='Move launch to October 29',
        actor='Program director', rationale='Security dependency moved',
        evidence_refs=[{'source': 'gmail', 'message_id': source}],
    )
    pg_conn.execute(
        "UPDATE decision_records SET outcome_status = 'pending' WHERE id = %s",
        (decision_id,),
    )
    for key, observation in [('downstream-a', 'divergent'), ('downstream-b', 'needs_review')]:
        impact_id = pg_conn.execute(
            """INSERT INTO decision_impacts
               (org_id, decision_id, target_project_id, artifact_key, label, observation, explanation)
               VALUES (%s, %s, %s, %s, %s, %s, 'Check follow-through') RETURNING id""",
            (org_id, decision_id, pid, key, key, observation),
        ).fetchone()['id']
        pg_conn.execute(
            """INSERT INTO portfolio_findings
               (org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs)
               VALUES (%s, 'outcome_follow_up', 'medium', %s, 'Check follow-through', %s::jsonb, %s::jsonb)""",
            (org_id, key, json.dumps([pid]), json.dumps([{'decision_impact_id': str(impact_id)}])),
        )

    rows = list_visible_decisions(pg_conn, org_id, member_id)
    assert len(rows) == 1
    row = rows[0]
    assert row['decision_text'] == 'Move launch to October 29'
    assert row['sources'] == ['gmail']
    assert row['current_impact_count'] == 2
    assert row['divergent_count'] == 1
    assert row['review_count'] == 1
    assert row['outcome_status'] == 'pending'


def test_decision_history_hides_personal_source_from_other_members(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Private Launch')
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('decision-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    source = message(pg_conn, org_id, 'Private executive decision.', owner)
    create_decision(
        pg_conn, org_id=org_id, project_id=pid, decision_text='Private decision',
        evidence_refs=[{'message_id': source}],
    )

    assert list_visible_decisions(pg_conn, org_id, member_id) == []
    visible = list_visible_decisions(pg_conn, org_id, owner)
    assert len(visible) == 1 and visible[0]['decision_text'] == 'Private decision'



def test_hidden_follow_through_does_not_leak_through_decision_counts(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Public decision project')
    decision_id = create_decision(
        pg_conn, org_id=org_id, project_id=pid, decision_text='Public decision'
    )
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('impact-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    private_source = message(pg_conn, org_id, 'Private downstream impact.', owner)
    impact_id = pg_conn.execute(
        """INSERT INTO decision_impacts
           (org_id, decision_id, target_project_id, artifact_key, label, observation, explanation, evidence_refs)
           VALUES (%s, %s, %s, 'private-impact', 'Private place', 'divergent', 'Private', %s::jsonb)
           RETURNING id""",
        (org_id, decision_id, pid, json.dumps([{'message_id': private_source}])),
    ).fetchone()['id']
    pg_conn.execute(
        """INSERT INTO portfolio_findings
           (org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs)
           VALUES (%s, 'outcome_follow_up', 'high', 'Private follow-through', 'Private', %s::jsonb, %s::jsonb)""",
        (org_id, json.dumps([pid]), json.dumps([
            {'decision_impact_id': str(impact_id)}, {'message_id': private_source}
        ])),
    )

    public_rows = list_visible_decisions(pg_conn, org_id, member_id)
    assert len(public_rows) == 1
    assert public_rows[0]['current_impact_count'] == 0
    assert public_rows[0]['divergent_count'] == 0

    owner_rows = list_visible_decisions(pg_conn, org_id, owner)
    assert owner_rows[0]['current_impact_count'] == 1
    assert owner_rows[0]['divergent_count'] == 1
