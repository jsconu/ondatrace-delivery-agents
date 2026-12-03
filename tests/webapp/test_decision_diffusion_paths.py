from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from tests.test_decision_diffusion import approved_change
from tests.test_decision_diffusion_paths import relationship, downstream, finding
from tests.test_execution_graph import project


def test_today_names_confirmed_path_as_inferred_follow_through(client, pg_conn, org_id):
    _, b, _, _, result = approved_change(pg_conn, org_id)
    c = project(pg_conn, org_id, 'Customer portal')
    relationship(pg_conn, org_id, b, c)
    refresh_decision_impacts(pg_conn, org_id)
    impact = downstream(pg_conn, org_id, result['decision_id'], c)
    item = finding(pg_conn, org_id, impact['id'])
    response = client.get(f"/orgs/{org_id}/today/items/finding/{item['id']}")
    assert response.status_code == 200
    assert 'Connected projects:' in response.text and 'API → Launch → Customer portal' in response.text
    assert 'needs review' in response.text
    assert "Confirmed connections do not establish that another team's plan changed." in response.text
    assert 'Review the originating decision' in response.text
