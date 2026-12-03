import json

from pmo_agents.portfolio_intelligence import calibration
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from tests.test_execution_graph import dependency, project, proposal
from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from tests.test_workspace_discovery import _message
from tests.test_semantic_claims import delivery_conflict


def findings(conn, org, n=5):
    pid = project(conn, org, 'Feedback project')
    return [str(conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, affected_project_ids) "
                            "VALUES (%s, 'shared_risk', 'high', 'Review risk', 'Evidence', %s::jsonb) RETURNING id",
                            (org, json.dumps([pid]))).fetchone()['id']) for _ in range(n)]


def test_feedback_is_personal_bounded_and_requires_five_distinct_reviews(pg_conn, org_id, member_id):
    view = AttentionView(pg_conn, org_id, member_id)
    ids = findings(pg_conn, org_id)
    for _ in range(6):
        calibration.record(pg_conn, org_id, member_id, view.item('finding', ids[0]), -1)
    assert not calibration.adjustments(pg_conn, org_id, member_id, view._visible)
    for fid in ids[1:]:
        calibration.record(pg_conn, org_id, member_id, view.item('finding', fid), -1)
    assert calibration.adjustments(pg_conn, org_id, member_id, view._visible) == {'shared_risk': -4}
    assert view.item('finding', ids[0])['ranking']['components']['feedback'] == -4
    pg_conn.execute("UPDATE portfolio_findings SET severity = 'critical' WHERE id = %s", (ids[0],))
    assert 'feedback' not in view.item('finding', ids[0])['ranking']['components']
    calibration.configure(pg_conn, org_id, member_id, 'disable')
    assert not calibration.adjustments(pg_conn, org_id, member_id, view._visible)
    calibration.configure(pg_conn, org_id, member_id, 'enable')
    calibration.configure(pg_conn, org_id, member_id, 'reset')
    assert not calibration.adjustments(pg_conn, org_id, member_id, view._visible)


def test_revoked_deleted_or_opted_out_samples_never_affect_ranking(pg_conn, org_id, member_id):
    view = AttentionView(pg_conn, org_id, member_id)
    ids = findings(pg_conn, org_id, 6)
    for fid in ids:
        calibration.record(pg_conn, org_id, member_id, view.item('finding', fid), 1)
    assert calibration.adjustments(pg_conn, org_id, member_id, view._visible) == {'shared_risk': 4}
    mid = _message(pg_conn, org_id, 'slack', 'Lead', 'Now restricted')
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs = %s::jsonb WHERE id = %s', (json.dumps([{'message_id': mid}]), ids[0]))
    pg_conn.execute('DELETE FROM portfolio_findings WHERE id = %s', (ids[1],))
    assert not calibration.adjustments(pg_conn, org_id, member_id, view._visible)
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'org' WHERE id = %s", (mid,))
    assert calibration.adjustments(pg_conn, org_id, member_id, view._visible)
    pg_conn.execute('UPDATE users SET analytics_opt_out = true WHERE id = %s', (member_id,))
    assert not calibration.adjustments(pg_conn, org_id, member_id, view._visible)



def test_semantic_conflict_feedback_uses_specific_calibration_key(pg_conn, org_id, member_id):
    _, _, finding, _ = delivery_conflict(pg_conn, org_id)
    view = AttentionView(pg_conn, org_id, member_id)
    item = view.item('finding', str(finding['id']))
    assert item['calibration_key'] == 'contradiction:delivery_commitment'

    calibration.record(pg_conn, org_id, member_id, item, 1)
    row = pg_conn.execute(
        "SELECT attention_kind FROM attention_feedback WHERE org_id = %s AND user_id = %s AND item_id = %s",
        (org_id, member_id, finding['id']),
    ).fetchone()
    assert row['attention_kind'] == 'contradiction:delivery_commitment'



def test_graph_connection_feedback_uses_relationship_specific_key_on_detail(pg_conn, org_id, member_id):
    dependency(pg_conn, org_id)
    assert refresh_execution_graph(pg_conn, org_id) == 1
    p = proposal(pg_conn, org_id)
    view = AttentionView(pg_conn, org_id, member_id)
    item = view.item('proposal', str(p['id']))
    assert item['calibration_key'] == 'possible_connection:dependency'

    calibration.record(pg_conn, org_id, member_id, item, 1)
    row = pg_conn.execute(
        "SELECT attention_kind FROM attention_feedback WHERE org_id = %s AND user_id = %s AND item_id = %s",
        (org_id, member_id, p['id']),
    ).fetchone()
    assert row['attention_kind'] == 'possible_connection:dependency'
