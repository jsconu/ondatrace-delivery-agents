"""The fictional walkthrough organization (scripts/seed_walkthrough_org.py) holds exactly the three items the plan asks for,
built by the real follow-through code, and stays quiet otherwise."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import seed_walkthrough_org as walkthrough  # noqa: E402

from pmo_agents import mcp_server  # noqa: E402
from pmo_agents.assistant_triage import status as triage_status  # noqa: E402


def _pm(conn, email="walkthrough.pm@example.com"):
    conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x')", (email,))
    return email


def _impacts(conn, org_id):
    return {r["artifact_key"].split(":")[0]: r for r in conn.execute(
        "SELECT * FROM decision_impacts WHERE org_id = %s", (org_id,)).fetchall()}


def test_today_holds_one_actionable_one_resolved_and_one_stale_item(pg_conn):
    made = walkthrough.seed(pg_conn, [_pm(pg_conn)])
    org, pm = made["org_id"], made["members"][0]
    today = mcp_server.what_needs_attention(pg_conn, org, pm)
    assert len(today["items"]) == 3
    by_why = {i["why"]: i for i in today["items"]}

    actionable = next(i for w, i in by_why.items() if "customer commitment" in w)
    assert actionable["severity"] == "high" and actionable["projects"]
    assert "Portal 2.0" in actionable["headline"]

    resolved = next(i for w, i in by_why.items() if "already shows the approved date" in w)
    assert "PLAT-412" in resolved["headline"]

    stale = next(i for w, i in by_why.items() if "has not been read since then" in w)
    assert "DM-88" in stale["headline"]

    observations = sorted(r["observation"] for r in pg_conn.execute(
        "SELECT observation FROM decision_impacts WHERE org_id = %s", (org,)).fetchall())
    assert observations == ["divergent", "divergent", "matches"]


def test_only_the_data_migration_jira_is_behind_and_nothing_waits_for_triage(pg_conn):
    made = walkthrough.seed(pg_conn, [_pm(pg_conn)])
    org, pm = made["org_id"], made["members"][0]
    health = mcp_server.what_needs_attention(pg_conn, org, pm)["source_health"]
    assert health["evidence_complete"] is False and health["sources_checked"] == 1
    behind, = health["sources_needing_attention"]
    assert (behind["source"], behind["project"], behind["state"]) == ("Jira", "Data Migration", "failing")
    assert "sign-in was rejected" in behind["reason"]
    assert triage_status(pg_conn, org, pm)["pending"] == 0
    assert pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id = %s", (org,)).fetchone()["automation_enabled"] is False


def test_the_evidence_a_tester_opens_is_fictional_and_readable(pg_conn):
    made = walkthrough.seed(pg_conn, [_pm(pg_conn)])
    org, pm = made["org_id"], made["members"][0]
    item = next(i for i in mcp_server.what_needs_attention(pg_conn, org, pm)["items"] if "customer commitment" in i["why"])
    detail = mcp_server.get_attention_item(pg_conn, org, pm, item["item_type"], item["item_id"])
    text = str(detail["evidence"])
    assert "Confirming SSO will be live" in text and "$420,000" in text
    assert "atlassian.net" not in str(detail) and "kestrel-demo.example.com" in str(_impacts(pg_conn, org))


def test_a_pending_change_for_testing_approve_is_added_only_on_request(pg_conn):
    made = walkthrough.seed(pg_conn, [_pm(pg_conn)])
    org, pm = made["org_id"], made["members"][0]
    walkthrough.add_proposal(pg_conn, org)
    items = mcp_server.what_needs_attention(pg_conn, org, pm)["items"]
    assert len(items) == 4 and sum(i["item_type"] == "proposal" for i in items) == 1
    assert triage_status(pg_conn, org, pm)["pending"] == 0


def test_seeding_twice_is_refused_and_reset_rebuilds_only_its_own_organization(pg_conn):
    email = _pm(pg_conn)
    first = walkthrough.seed(pg_conn, [email])["org_id"]
    with pytest.raises(SystemExit):
        walkthrough.seed(pg_conn, [email])
    assert walkthrough.reset(pg_conn) is True
    second = walkthrough.seed(pg_conn, [email])["org_id"]
    assert second != first
    pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Someone else''s project', 'finalized')",
                    (second,))
    with pytest.raises(SystemExit):
        walkthrough.reset(pg_conn)
    assert walkthrough.find_org(pg_conn) == second


def test_owner_by_id_and_a_pm_added_later_see_the_same_three_items(pg_conn):
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('owner@example.com', 'x') RETURNING id")
                .fetchone()["id"])
    org = walkthrough.seed(pg_conn, [], owner)["org_id"]
    assert pg_conn.execute("SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org, owner)).fetchone()["is_owner"]
    pm, = walkthrough.add_members(pg_conn, org, [_pm(pg_conn)])
    assert walkthrough.add_members(pg_conn, org, [pm]) == [pm]   # running it again only re-adds
    roles = pg_conn.execute("SELECT count(*) AS n FROM project_members m JOIN projects p ON p.id = m.project_id "
                            "WHERE p.org_id = %s AND m.user_id = %s AND m.role = 'manager'", (org, pm)).fetchone()["n"]
    assert roles == 3
    for person in (owner, pm):
        assert len(mcp_server.what_needs_attention(pg_conn, org, person)["items"]) == 3


def test_unknown_member_is_refused_before_anything_is_saved(pg_conn):
    with pytest.raises(SystemExit):
        walkthrough.seed(pg_conn, ["nobody@example.com"])
    assert walkthrough.find_org(pg_conn) is None
