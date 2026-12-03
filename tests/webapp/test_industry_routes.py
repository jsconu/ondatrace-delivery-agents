import pytest

from pmo_agents.industry_watch import tools
from pmo_agents.industry_watch.brief import Brief


def _project(conn, org_id):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal 2.0', 'finalized') RETURNING id", (org_id,),
    ).fetchone()["id"])


def _act_item(conn, org_id, project_id):
    return tools.save_item(conn, org_id, {
        "url": "https://example.gov/rule", "title": "New portal rule", "source_name": "Example agency", "published": None,
        "kind": "regulation", "urgency": "act", "summary": "Summary.", "why_it_matters": "Why.",
        "suggested_action": "Review the charter.", "influence": "A new rule requires multi-factor sign-in, so Portal 2.0's SSO work has to include it.",
        "people_side": [["Tell support.", "inference"]], "project_ids": [project_id],
    })


def test_an_unmatched_change_becomes_its_own_suggestion_on_today(client, pg_conn, org_id):
    item_id = _act_item(pg_conn, org_id, _project(pg_conn, org_id))
    today = client.get(f"/orgs/{org_id}/today").text
    assert "New portal rule" in today and "Review the charter." in today   # its own title and next step
    assert "outside change" in today
    assert f"/orgs/{org_id}/industry#item-{item_id}" in today

    page = client.get(f"/orgs/{org_id}/industry").text
    assert f'id="item-{item_id}"' in page and "Review the charter." not in page   # the brief explains; actions live on Today


def test_owner_saves_the_profile(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/industry/profile",
                       data={"enabled": "yes", "industry": "Healthcare software", "vendors": "Stratus"}, follow_redirects=False)
    assert resp.status_code == 303
    profile = tools.fetch_profile(pg_conn, org_id)
    assert profile["enabled"] and profile["vendors"] == "Stratus"


def test_members_can_read_but_not_configure_or_run(member_client, pg_conn, org_id):
    assert member_client.get(f"/orgs/{org_id}/industry").status_code == 200
    assert member_client.post(f"/orgs/{org_id}/industry/profile", data={"enabled": "yes"}).status_code == 403
    assert member_client.post(f"/orgs/{org_id}/industry/run").status_code == 403


def test_run_when_off_explains_itself(client, org_id):
    resp = client.post(f"/orgs/{org_id}/industry/run", follow_redirects=False)
    assert resp.status_code == 303 and "Turn%20industry%20watch%20on" in resp.headers["location"]


def test_marking_an_item_done_removes_it_from_today(client, pg_conn, org_id):
    item_id = _act_item(pg_conn, org_id, _project(pg_conn, org_id))
    client.post(f"/orgs/{org_id}/industry/items/{item_id}/status", data={"status": "done"})
    assert Brief(pg_conn, org_id).needs_action() == []


def test_owner_tunes_the_brief(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/industry/weights", data={"w_market": "less", "w_security": "more"}, follow_redirects=False)
    assert resp.status_code == 303
    assert tools.fetch_profile(pg_conn, org_id)["kind_weights"] == {"market": "less", "security": "more"}
    client.post(f"/orgs/{org_id}/industry/suggestions", data={"field": "vendors", "value": "Slack"})
    assert tools.fetch_profile(pg_conn, org_id)["vendors"] == "Slack"
    assert client.post(f"/orgs/{org_id}/industry/suggestions", data={"field": "enabled", "value": "x"}).status_code == 400


def test_members_cannot_tune(member_client, org_id):
    assert member_client.post(f"/orgs/{org_id}/industry/weights", data={"w_market": "less"}).status_code == 403
    assert member_client.post(f"/orgs/{org_id}/industry/suggestions", data={"field": "topics", "value": "x"}).status_code == 403


def test_prompt_is_embedded_in_a_matching_today_suggestion(client, pg_conn, org_id):
    from tests.webapp.test_today_item_routes import _conflict
    _conflict(pg_conn, org_id)
    project_id = pg_conn.execute("SELECT id FROM projects WHERE org_id = %s AND project_name = 'Customer Launch'", (org_id,)).fetchone()["id"]
    item_id = _act_item(pg_conn, org_id, str(project_id))
    today = client.get(f"/orgs/{org_id}/today").text
    card_start = today.index("Conflicting target completion date")
    assert today.index(f"/orgs/{org_id}/industry#item-{item_id}") > card_start
    assert "outside change</span>" not in today   # embedded in the matching suggestion, not its own card
    assert "Portal 2.0&#39;s SSO work has to include it." in today   # shown as context, not an action
    assert "Review the charter." not in today



def test_check_now_waits_after_a_recent_run(client, pg_conn, org_id):
    tools.save_profile(pg_conn, org_id, True, {"industry": "Healthcare"})
    tools.mark_run(pg_conn, org_id)
    resp = client.post(f"/orgs/{org_id}/industry/run", follow_redirects=False)
    assert resp.status_code == 303 and "checked%20in%20the%20last" in resp.headers["location"]


def test_stored_research_requires_relevance_confirmation_before_one_hop_graph_impact(
    client, pg_conn, org_id
):
    source_project = _project(pg_conn, org_id)
    target_project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) "
        "VALUES (%s, 'Customer Rollout', 'finalized') RETURNING id",
        (org_id,),
    ).fetchone()['id'])
    _act_item(pg_conn, org_id, source_project)
    pg_conn.execute(
        "INSERT INTO project_relationships "
        "(org_id, source_project_id, target_project_id, relationship_type, confidence) "
        "VALUES (%s, %s, %s, 'dependency', 1.0)",
        (org_id, source_project, target_project),
    )

    refreshed = client.post(
        f'/orgs/{org_id}/attention/connections/refresh',
        follow_redirects=False,
    )
    assert refreshed.status_code == 303

    proposal = pg_conn.execute(
        "SELECT * FROM state_change_proposals "
        "WHERE org_id = %s AND target_type = 'industry_impact' AND status = 'open'",
        (org_id,),
    ).fetchone()
    assert proposal
    proposal_id = str(proposal['id'])
    proposal_page = client.get(f'/orgs/{org_id}/today/items/proposal/{proposal_id}')
    assert proposal_page.status_code == 200
    assert 'Industry research · inferred summary' in proposal_page.text
    assert 'https://example.gov/rule' in proposal_page.text
    assert 'Confirmation records project relevance, not verification of every claim in the article.' in proposal_page.text
    assert 'Accepting confirms relevance to this project. Downstream effects remain inferences for review.' in proposal_page.text

    accepted = client.post(
        f'/orgs/{org_id}/attention/proposals/{proposal_id}/review',
        data={'status': 'accepted'},
        follow_redirects=False,
    )
    assert accepted.status_code == 303

    impact = pg_conn.execute(
        "SELECT * FROM portfolio_findings "
        "WHERE org_id = %s AND finding_type = 'cross_project_impact' AND status = 'open'",
        (org_id,),
    ).fetchone()
    assert impact
    detail = client.get(f"/orgs/{org_id}/today/items/finding/{impact['id']}")
    assert detail.status_code == 200
    assert 'Outside change may reach Customer Rollout' in detail.text
    assert 'Downstream impact remains an inference.' in detail.text
    assert 'This knock-on effect is still an inference; reviewing it does not change either project' in detail.text
    assert pg_conn.execute(
        "SELECT 1 FROM decision_records WHERE org_id = %s AND decision_text LIKE 'Industry relevance accepted:%%'",
        (org_id,),
    ).fetchone()


@pytest.fixture(autouse=True)
def _purchased_addon(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
