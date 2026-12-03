from pmo_agents.entitlements import grant_entitlement
import json
import pytest

from pmo_agents.industry_watch.tools import save_item
from pmo_agents.portfolio_intelligence.industry_graph import refresh_industry_impacts
from pmo_agents.portfolio_intelligence.cross_project import derive_cross_project_findings, refresh_cross_project_findings
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_execution import accept_state_change_proposal, StaleProposalError
from pmo_agents.state_change_proposals import review_state_change_proposal
from tests.test_execution_graph import project
from tests.test_workspace_discovery import _message


def setup(conn, org):
    grant_entitlement(conn, org, "industry_watch")
    a, b = project(conn, org, 'API'), project(conn, org, 'Launch')
    iid = save_item(conn, org, dict(url='https://example.com/vendor-notice', title='Vendor API change', kind='vendor', urgency='act',
        summary='The vendor plans a change.', why_it_matters='API may need work.', suggested_action='Check compatibility.',
        influence='The API could need a new version.', project_ids=[a]))
    rel = conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type) "
                       "VALUES (%s, %s, %s, 'dependency') RETURNING id", (org, a, b)).fetchone()['id']
    return a, b, iid, str(rel)


def proposal(conn, org):
    return dict(conn.execute("SELECT * FROM state_change_proposals WHERE org_id = %s AND target_type = 'industry_impact' ORDER BY created_at, id", (org,)).fetchone())


def test_industry_requires_human_relevance_before_confirmed_graph_propagation(pg_conn, org_id, member_id):
    a, b, iid, _ = setup(pg_conn, org_id)
    assert refresh_industry_impacts(pg_conn, org_id) == 1
    assert refresh_industry_impacts(pg_conn, org_id) == 0
    assert derive_cross_project_findings(pg_conn, org_id) == []
    p = proposal(pg_conn, org_id)
    detail = AttentionView(pg_conn, org_id, member_id).item('proposal', str(p['id']))
    assert detail['verification_status'] == 'inferred'
    assert detail['evidence'][0]['url'] == 'https://example.com/vendor-notice'
    assert detail['evidence'][0]['excerpt'] is None
    accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='Reviewer')
    finding, = derive_cross_project_findings(pg_conn, org_id)
    assert finding['affected_project_ids'] == [a, b] and 'remains an inference' in finding['explanation']
    row = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()
    pg_conn.execute("UPDATE portfolio_findings SET status = 'dismissed' WHERE id = %s", (row['id'],))
    refresh_cross_project_findings(pg_conn, org_id)
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id = %s', (row['id'],)).fetchone()['status'] == 'dismissed'
    pg_conn.execute("UPDATE industry_items SET status = 'done' WHERE id = %s", (iid,))
    refresh_cross_project_findings(pg_conn, org_id)
    assert not pg_conn.execute('SELECT currently_supported FROM portfolio_findings WHERE id = %s', (row['id'],)).fetchone()['currently_supported']


def test_stale_research_and_rejection_are_never_accepted_silently(pg_conn, org_id):
    _, _, iid, _ = setup(pg_conn, org_id)
    refresh_industry_impacts(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    pg_conn.execute("UPDATE industry_items SET summary = 'Changed research' WHERE id = %s", (iid,))
    with pytest.raises(StaleProposalError):
        accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='Reviewer')
    review_state_change_proposal(pg_conn, str(p['id']), status='rejected', reviewed_by='Reviewer', review_reason='No impact here')
    assert refresh_industry_impacts(pg_conn, org_id) == 0
    assert not derive_cross_project_findings(pg_conn, org_id)
    assert pg_conn.execute('SELECT count(*) AS n FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1


def test_industry_propagation_inherits_private_relationship_evidence(pg_conn, org_id, member_id):
    _, _, _, rel = setup(pg_conn, org_id)
    mid = _message(pg_conn, org_id, 'slack', 'Private channel', 'Restricted connection')
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    pg_conn.execute('UPDATE project_relationships SET evidence_refs = %s::jsonb WHERE id = %s', (json.dumps([{'message_id': mid}]), rel))
    refresh_industry_impacts(pg_conn, org_id)
    accept_state_change_proposal(pg_conn, org_id, str(proposal(pg_conn, org_id)['id']), reviewed_by='Reviewer')
    fid = str(pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['id'])
    assert AttentionView(pg_conn, org_id, member_id).item('finding', fid) is None
