from pmo_agents.decisions import create_decision
from tests.test_execution_graph import project


def test_decision_history_page_is_a_quick_execution_reference(client, pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Atlas')
    create_decision(
        pg_conn, org_id=org_id, project_id=pid,
        decision_text='Move Atlas launch to October 29',
        actor='Program director',
        rationale='Security dependency moved',
    )

    response = client.get(f'/orgs/{org_id}/decisions')
    assert response.status_code == 200
    assert 'Decisions' in response.text
    assert 'Move Atlas launch to October 29' in response.text
    assert 'Security dependency moved' in response.text
    assert 'Affected places' in response.text
