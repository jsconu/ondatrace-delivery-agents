from pmo_agents.entitlements import grant_entitlement
from pmo_agents import guidance
from pmo_agents.industry_watch import tools as iw


def _project(conn, org_id, name):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id", (org_id, name),
    ).fetchone()["id"])


def test_annotate_adds_every_kind_of_guidance_and_returns_unplaced_changes(pg_conn, org_id, member_id):
    grant_entitlement(pg_conn, org_id, "industry_watch")
    grant_entitlement(pg_conn, org_id, "coaching")
    portal, api = _project(pg_conn, org_id, "Portal"), _project(pg_conn, org_id, "API")
    for pid, url in ((portal, "https://a.example/1"), (api, "https://a.example/2")):
        iw.save_item(pg_conn, org_id, {
            "url": url, "title": "T", "source_name": None, "published": None, "kind": "regulation", "urgency": "act",
            "summary": "S", "why_it_matters": "W", "suggested_action": "A", "influence": "Context.",
            "people_side": [], "project_ids": [pid],
        })
    items = [{"kind": "cross_project_impact", "project_ids": [portal], "projects": [{"id": portal, "name": "Portal"}]}]

    unplaced = guidance.annotate(pg_conn, org_id, member_id, items)

    [item] = items
    assert item["people_side"] and item["coaching_tip"]["personal"] is False
    assert [p["url"] for p in item["industry_prompts"]] == ["https://a.example/1"]
    assert [p["url"] for p in unplaced] == ["https://a.example/2"]


def _item_for(conn, org_id, project_id, url):
    iw.save_item(conn, org_id, {
        "url": url, "title": "T", "source_name": None, "published": None, "kind": "regulation", "urgency": "act",
        "summary": "S", "why_it_matters": "W", "suggested_action": "A", "influence": "Context.",
        "people_side": [], "project_ids": [project_id],
    })


def test_no_outside_changes_without_industry_watch_access(pg_conn, org_id, member_id):
    portal = _project(pg_conn, org_id, "Portal")
    _item_for(pg_conn, org_id, portal, "https://a.example/1")
    items = [{"kind": "cross_project_impact", "project_ids": [portal], "projects": [{"id": portal, "name": "Portal"}]}]

    assert guidance.annotate(pg_conn, org_id, member_id, items, industry=False) == []
    assert "industry_prompts" not in items[0]
    assert items[0]["people_side"]   # the rest of the guidance still comes through


def test_a_scoped_viewer_gets_only_their_projects_outside_changes(pg_conn, org_id, member_id):
    grant_entitlement(pg_conn, org_id, "industry_watch")
    grant_entitlement(pg_conn, org_id, "coaching")
    portal, api = _project(pg_conn, org_id, "Portal"), _project(pg_conn, org_id, "API")
    _item_for(pg_conn, org_id, portal, "https://a.example/1")
    _item_for(pg_conn, org_id, api, "https://a.example/2")

    unplaced = guidance.annotate(pg_conn, org_id, member_id, [], only_projects={portal})

    assert [p["url"] for p in unplaced] == ["https://a.example/1"]
