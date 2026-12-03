import json

from datetime import datetime, timedelta, timezone

from pmo_agents.portfolio_intelligence import detector_calibration
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import dependency, project


NOW = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def _reviewed_relationship(conn, org_id, source, target, index, status='verified',
                           relationship_type='dependency', reviewed_at=NOW):
    inference_key = f'inference-{relationship_type}-{index}'
    graph_id = str(conn.execute(
        """INSERT INTO execution_graph_relationships
           (org_id, source_project_id, target_project_id, relationship_type,
            identity_key, inference_key, description, evidence_refs, confidence,
            status, reviewed_by, reviewed_at)
           VALUES (%s, %s, %s, %s, %s, %s, 'Reviewed relationship',
                   '[{"kind":"test"}]'::jsonb, .8, %s, 'reviewer', %s)
           RETURNING id""",
        (
            org_id, source, target, relationship_type,
            f'identity-{relationship_type}-{index}',
            inference_key,
            status, reviewed_at,
        ),
    ).fetchone()['id'])
    proposal_id = create_state_change_proposal(
        conn,
        org_id=org_id,
        project_id=source,
        target_type='execution_relationship',
        target_id=graph_id,
        field_name='create',
        proposed_value={
            'source_project_id': source,
            'target_project_id': target,
            'relationship_type': relationship_type,
            'inference_key': inference_key,
        },
        rationale='Reviewed relationship',
        evidence_refs=[{'source': 'test', 'excerpt': 'Reviewed relationship'}],
        confidence=.8,
        proposed_by='test',
    )
    conn.execute(
        """UPDATE state_change_proposals
           SET status = %s, reviewed_by = 'reviewer', reviewed_at = %s
           WHERE id = %s""",
        ('accepted' if status == 'verified' else 'rejected', reviewed_at, proposal_id),
    )


def test_review_calibration_requires_enough_final_reviews(pg_conn, org_id):
    source = project(pg_conn, org_id, 'Source')
    target = project(pg_conn, org_id, 'Target')
    for i in range(detector_calibration.MIN_REVIEWS - 1):
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'verified')
    assert detector_calibration.adjustments(pg_conn, org_id, now=NOW) == {}

    _reviewed_relationship(pg_conn, org_id, source, target, 99, 'verified')
    assert detector_calibration.adjustments(pg_conn, org_id, now=NOW) == {
        'possible_connection:dependency': 2
    }


def test_rejections_can_downrank_but_deferrals_and_old_reviews_do_not_count(pg_conn, org_id):
    source = project(pg_conn, org_id, 'Source')
    target = project(pg_conn, org_id, 'Target')
    old = NOW - timedelta(days=detector_calibration.LOOKBACK_DAYS + 1)
    for i in range(8):
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'rejected')
    for i in range(8, 18):
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'verified', reviewed_at=old)
    # A deferred review remains inferred and is intentionally not a yes/no quality signal.
    pg_conn.execute(
        """INSERT INTO execution_graph_relationships
           (org_id, source_project_id, target_project_id, relationship_type,
            identity_key, inference_key, description, evidence_refs, confidence,
            status, reviewed_by, reviewed_at)
           VALUES (%s, %s, %s, 'dependency', 'deferred-id', 'deferred-key',
                   'Deferred', '[{"kind":"test"}]'::jsonb, .8, 'inferred', 'reviewer', %s)""",
        (org_id, source, target, NOW),
    )
    stats = detector_calibration.graph_review_stats(pg_conn, org_id, now=NOW)['dependency']
    assert stats['reviewed'] == 8
    assert stats['accepted'] == 0
    assert detector_calibration.adjustments(pg_conn, org_id, now=NOW) == {
        'possible_connection:dependency': -2
    }


def test_review_history_is_relationship_type_specific(pg_conn, org_id):
    source = project(pg_conn, org_id, 'Source')
    target = project(pg_conn, org_id, 'Target')
    for i in range(8):
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'verified', 'dependency')
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'rejected', 'shared_resource')
    assert detector_calibration.adjustments(pg_conn, org_id, now=NOW) == {
        'possible_connection:dependency': 2,
        'possible_connection:shared_resource': -2,
    }


def test_attention_explains_small_org_review_history_adjustment(pg_conn, org_id, member_id):
    source = project(pg_conn, org_id, 'Historical source')
    target = project(pg_conn, org_id, 'Historical target')
    for i in range(8):
        _reviewed_relationship(pg_conn, org_id, source, target, i, 'verified')

    dependency(pg_conn, org_id)
    assert refresh_execution_graph(pg_conn, org_id) == 1
    item = AttentionView(pg_conn, org_id, member_id).queue(limit=1)[0]
    assert item['calibration_key'] == 'possible_connection:dependency'
    assert item['ranking']['components']['review_history'] == 2
    assert any('confirmations and rejections' in reason for reason in item['ranking']['reasons'])



def test_private_review_history_does_not_calibrate_other_members(pg_conn, org_id, member_id):
    source = project(pg_conn, org_id, 'Private history source')
    target = project(pg_conn, org_id, 'Private history target')
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('calibration-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute(
        "INSERT INTO user_orgs (org_id, user_id, can_access_portfolio) VALUES (%s, %s, true)",
        (org_id, owner),
    )
    private_message = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, author, body, is_personal, owner_user_id)
           VALUES (%s, 'gmail', 'Private', 'Private relationship evidence', true, %s)
           RETURNING id""",
        (org_id, owner),
    ).fetchone()['id'])

    for i in range(detector_calibration.MIN_REVIEWS):
        graph_id = str(pg_conn.execute(
            """INSERT INTO execution_graph_relationships
               (org_id, source_project_id, target_project_id, relationship_type,
                identity_key, inference_key, description, evidence_refs, confidence,
                status, reviewed_by, reviewed_at)
               VALUES (%s, %s, %s, 'dependency', %s, %s, 'Private reviewed relationship',
                       %s::jsonb, .9, 'verified', 'reviewer', %s)
               RETURNING id""",
            (
                org_id, source, target, f'private-identity-{i}', f'private-inference-{i}',
                json.dumps([{'message_id': private_message}]), NOW,
            ),
        ).fetchone()['id'])
        proposal_id = create_state_change_proposal(
            pg_conn,
            org_id=org_id,
            project_id=source,
            target_type='execution_relationship',
            target_id=graph_id,
            field_name='create',
            proposed_value={
                'source_project_id': source,
                'target_project_id': target,
                'relationship_type': 'dependency',
                'inference_key': f'private-inference-{i}',
            },
            rationale='Private reviewed relationship',
            evidence_refs=[{'message_id': private_message}],
            confidence=.9,
            proposed_by='test',
        )
        pg_conn.execute(
            "UPDATE state_change_proposals SET status = 'accepted', reviewed_by = 'reviewer', reviewed_at = %s "
            "WHERE id = %s",
            (NOW, proposal_id),
        )

    other_view = AttentionView(pg_conn, org_id, member_id)
    owner_view = AttentionView(pg_conn, org_id, owner)
    assert detector_calibration.adjustments(
        pg_conn, org_id, other_view._visible, now=NOW
    ) == {}
    assert detector_calibration.adjustments(
        pg_conn, org_id, owner_view._visible, now=NOW
    ) == {'possible_connection:dependency': 2}
