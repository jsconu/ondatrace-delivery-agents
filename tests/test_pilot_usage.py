"""Pilot usage (pmo_agents/pilot_usage.py): counts and dates per person, alphabetical, never content;
a project manager sees only their own row."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from pmo_agents import pilot_time, pilot_usage
from pmo_agents.portfolio_intelligence import item_actions
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project


def _person(conn, org_id, email, role):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, work_role) VALUES (%s, %s, %s)", (uid, org_id, role))
    return uid


@pytest.fixture()
def people(pg_conn, org_id):
    return {"zed": _person(pg_conn, org_id, "zed@acme.com", "project_manager"),
            "amy": _person(pg_conn, org_id, "amy@acme.com", "leader")}


def test_counts_tools_reviews_and_time_checks(pg_conn, org_id, people):
    project = seed_project(pg_conn, org_id, "Atlas")
    pg_conn.execute("INSERT INTO meeting_platform_connections (user_id, provider, access_token) VALUES (%s, 'zoom', 'x')",
                    (people["zed"],))
    proposal = create_state_change_proposal(pg_conn, org_id=org_id, project_id=project, target_type="risk", field_name="create",
                                            proposed_value={"description": "Vendor may slip", "severity": "high"},
                                            rationale="r", evidence_refs=[])
    pg_conn.execute("UPDATE state_change_proposals SET status = 'accepted', reviewed_by = 'zed@acme.com', reviewed_at = now() "
                    "WHERE id = %s", (proposal,))
    item_actions.record(pg_conn, org_id, "proposal", proposal, people["amy"], "acknowledge")
    pilot_time.save(pg_conn, org_id, people["zed"], "baseline", {"chasing": 2})
    rows = pilot_usage.people(pg_conn, org_id)
    assert [r["email"] for r in rows if r["email"] in ("amy@acme.com", "zed@acme.com")] == ["amy@acme.com", "zed@acme.com"]
    zed = next(r for r in rows if r["email"] == "zed@acme.com")
    amy = next(r for r in rows if r["email"] == "amy@acme.com")
    assert zed["tools"] == ["Meetings (Zoom)"] and zed["reviews_week"] == 1 and zed["time_checks"] == ["baseline"]
    assert amy["reviews_total"] == 1 and amy["tools"] == []
    later = pilot_usage.people(pg_conn, org_id, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
    assert next(r for r in later if r["email"] == "zed@acme.com")["reviews_week"] == 0


def test_a_project_manager_gets_only_their_own_row(pg_conn, org_id, people):
    assert [r["email"] for r in pilot_usage.people(pg_conn, org_id, only_user_id=people["zed"])] == ["zed@acme.com"]
    assert pilot_usage.can_see_everyone({"is_owner": False}, "leader")
    assert pilot_usage.can_see_everyone({"is_owner": True}, None)
    assert not pilot_usage.can_see_everyone({"is_owner": False}, "project_manager")


def test_last_active_never_exposes_another_organizations_activity(pg_conn, org_id, people):
    now = datetime(2026, 10, 13, tzinfo=timezone.utc)
    pm = people["zed"]
    other_org = str(uuid4())
    # The account session and a visit to another workspace are more recent than
    # the most recent visit to this org. A leader here must not learn about them.
    pg_conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at, last_seen_at) VALUES (%s, %s, %s, %s)",
        (f"multi-org-{uuid4()}", pm, now + timedelta(days=1), now),
    )
    pg_conn.execute(
        "INSERT INTO page_views (user_id, org_id, path, viewed_at) VALUES (%s, %s, %s, %s)",
        (pm, other_org, f"/orgs/{other_org}/today", now),
    )
    row = next(p for p in pilot_usage.people(pg_conn, org_id) if p["user_id"] == pm)
    assert row["last_active"] is None

    own_visit = now - timedelta(days=2)
    pg_conn.execute(
        "INSERT INTO page_views (user_id, org_id, path, viewed_at) VALUES (%s, %s, %s, %s)",
        (pm, org_id, f"/orgs/{org_id}/today", own_visit),
    )
    row = next(p for p in pilot_usage.people(pg_conn, org_id) if p["user_id"] == pm)
    assert row["last_active"] == own_visit
