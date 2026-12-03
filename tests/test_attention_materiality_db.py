from datetime import date, timedelta
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.claims import detect_claim_conflicts, record_claim
from pmo_agents.portfolio_intelligence.contradictions import promote_open_contradictions_to_attention
from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import project, task
from tests.test_semantic_claims import message


def test_ranking_crosses_page_and_item_kind_boundaries(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    for index in range(55):
        pg_conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation) "
                        "VALUES (%s, 'shared_risk', 'low', %s, 'Background')", (org_id, f'Low {index}'))
    tid = task(pg_conn, pid, 'Due now')
    proposal_id = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='task', target_id=tid,
                                              field_name='due_date', proposed_value=date.today().isoformat(), rationale='Urgent')
    view = AttentionView(pg_conn, org_id, member_id)
    items = view.queue(limit=1)
    assert len(items) == 1 and str(items[0]['id']) == proposal_id
    assert items[0]['ranking']['components']['urgency'] == 24
    assert view.count() == 56 and len(view.queue(limit=500)) == 56
    detail = view.item('proposal', proposal_id)
    assert detail['ranking'] == items[0]['ranking']
    assert view.queue(limit=0) == []



def test_explicit_customer_commitment_constraint_gets_customer_exposure_weight(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Customer Launch')
    for predicate, value in [
        ('target_completion_date', '2026-10-22'),
        ('committed_delivery_date', '2026-10-20'),
    ]:
        source = message(pg_conn, org_id, f'{predicate}: {value}')
        assert record_claim(
            pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
            predicate=predicate, value=value,
            evidence_refs=[{'source': 'gmail', 'message_id': source}],
        )
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1

    item = AttentionView(pg_conn, org_id, member_id).queue(limit=1)[0]
    assert item['kind'] == 'contradiction'
    assert item['customer_facing'] is True
    assert item['ranking']['components']['customer_exposure'] == 24



def test_shared_customer_commitment_connection_gets_customer_exposure_weight(pg_conn, org_id, member_id):
    first = project(pg_conn, org_id, 'Implementation')
    second = project(pg_conn, org_id, 'Renewal')
    source = message(pg_conn, org_id, 'Both workstreams committed to October 20, 2026.')
    for pid in (first, second):
        assert record_claim(
            pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
            predicate='committed_delivery_date', value='2026-10-20',
            evidence_refs=[{'source': 'salesforce', 'message_id': source}],
        )

    assert refresh_execution_graph(pg_conn, org_id) == 1
    item = AttentionView(pg_conn, org_id, member_id).queue(limit=1)[0]
    assert item['kind'] == 'possible_connection'
    assert item['calibration_key'] == 'possible_connection:shared_commitment'
    assert item['customer_facing'] is True
    assert item['ranking']['components']['customer_exposure'] == 24
