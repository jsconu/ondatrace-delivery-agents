import json

import pytest

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.source_access import set_message_access
from tests.test_execution_graph import project, risk
from tests.test_source_acl import owner
from tests.test_workspace_discovery import _message


@pytest.mark.parametrize('status', ['dismissed', 'resolved'])
def test_transitive_evidence_changes_preserve_propagated_review_and_privacy(pg_conn, org_id, member_id, status):
    admin = owner(pg_conn, org_id)
    a, b, c = [project(pg_conn, org_id, name) for name in ('API', 'Launch', 'Vendor')]
    risk(pg_conn, a)
    private = _message(pg_conn, org_id, 'slack', 'Lead', 'Original supporting evidence')
    pg_conn.execute('UPDATE risk_register SET evidence = %s::jsonb WHERE project_id = %s',
                    (json.dumps([{'message_id': private}]), a))
    relationship = str(pg_conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type) "
        "VALUES (%s, %s, %s, 'dependency') RETURNING id", (org_id, a, b)).fetchone()['id'])
    refresh_cross_project_findings(pg_conn, org_id)
    first = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()
    pg_conn.execute('UPDATE portfolio_findings SET status = %s WHERE id = %s', (status, first['id']))
    set_message_access(pg_conn, org_id, private, actor_user_id=admin, mode='revoked')
    new_refs = [{'kind': 'risk', 'project_id': c, 'key': 'vendor'},
                {'kind': 'project_relationship', 'relationship_id': relationship, 'excerpt': 'Additional context'},
                {'kind': 'issue', 'project_id': c, 'key': 'supplier'},
                {'kind': 'industry_impact', 'industry_impact_id': '00000000-0000-0000-0000-000000000001'}]
    pg_conn.execute('UPDATE risk_register SET evidence = %s::jsonb WHERE project_id = %s', (json.dumps(new_refs), a))
    refresh_cross_project_findings(pg_conn, org_id)
    refresh_cross_project_findings(pg_conn, org_id)
    findings = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchall()
    assert len(findings) == 1
    current = findings[0]
    assert current['id'] == first['id'] and current['status'] == status and current['currently_supported']
    assert current['first_observed_at'] == first['first_observed_at']
    assert {'message_id': private} in current['evidence_refs']
    assert all(ref in current['evidence_refs'] for ref in new_refs)
    assert AttentionView(pg_conn, org_id, member_id).item('finding', str(first['id'])) is None


def test_distinct_source_risks_and_relationships_keep_separate_findings(pg_conn, org_id):
    a, b, c = [project(pg_conn, org_id, name) for name in ('API', 'Launch', 'Portal')]
    risk(pg_conn, a)
    pg_conn.execute("INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, first_detected_date, still_open) "
        "VALUES (%s, 'capacity', 'Capacity is constrained', 'resources', 'high', CURRENT_DATE, true)", (a,))
    for target in (b, c):
        pg_conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type) "
                        "VALUES (%s, %s, %s, 'dependency')", (org_id, a, target))
    refresh_cross_project_findings(pg_conn, org_id)
    ids = {str(r['id']) for r in pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchall()}
    assert len(ids) == 4
    refresh_cross_project_findings(pg_conn, org_id)
    assert {str(r['id']) for r in pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchall()} == ids
