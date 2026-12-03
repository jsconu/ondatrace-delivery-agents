"""REL-01: an assistant must be told when what Ondatrace knows may be incomplete (pmo_agents/mcp_source_health.py)."""
import asyncio
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents import mcp_source_health
from pmo_agents.mcp_server import build_server, get_project_status, what_needs_attention
from pmo_agents.project_members import set_project_member

LEAKY_ERROR = "HTTP 403 Forbidden from secret-acme.atlassian.net: token ghp_SECRET123 cannot read project KEY-9"


@pytest.fixture(autouse=True)
def automation_on(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))


def _project(conn, org, name):
    return str(conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
                            (org, name)).fetchone()["id"])


def _connector(conn, org, project, kind="jira", category="ppm"):
    return str(conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category, enabled) VALUES (%s, %s, %s, %s, true) RETURNING id",
        (org, project, kind, category)).fetchone()["id"])


def _run(conn, org, key, status, minutes_ago, result=None, job="connector_sync", error=None):
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error, result) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
        (job, key, org, status, at, at, error, json.dumps(result or {})))


def _user(conn, org, email, portfolio=True):
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, %s)", (user, org, portfolio))
    return user


def test_nothing_connected_is_never_called_complete(pg_conn, org_id, member_id):
    health = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert health["evidence_complete"] is False and health["sources"] == []
    assert "complete picture" in health["warning"]


def test_working_sources_make_the_evidence_complete(pg_conn, org_id, member_id):
    connector = _connector(pg_conn, org_id, _project(pg_conn, org_id, "Alpha"))
    _run(pg_conn, org_id, connector, "succeeded", 10, {"tasks_created": 1})
    health = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert health["evidence_complete"] is True and health["warning"] is None
    assert health["sources"][0]["state"] == "ok" and not health["sources"][0]["evidence_may_be_incomplete"]


def test_a_failing_source_keeps_its_last_good_check_and_says_why_without_leaking_the_error(pg_conn, org_id, member_id):
    connector = _connector(pg_conn, org_id, _project(pg_conn, org_id, "Alpha"))
    _run(pg_conn, org_id, connector, "succeeded", 180, {"tasks_created": 2})
    _run(pg_conn, org_id, connector, "failed", 5, error=LEAKY_ERROR)

    health = mcp_source_health.source_health(pg_conn, org_id, member_id)
    (source,) = health["sources"]
    assert source["state"] == "failing" and source["evidence_may_be_incomplete"]
    assert source["last_successful_check"] and source["most_recent_attempt"] > source["last_successful_check"]
    assert source["reason"].startswith("Insufficient access")
    assert health["evidence_complete"] is False and "may be out of date" in health["warning"]
    text = json.dumps(health)
    assert "secret-acme" not in text and "ghp_SECRET123" not in text and "KEY-9" not in text


@pytest.mark.parametrize("minutes_ago,result,expected", [(200, {"pulled": 0}, "stale"), (10, {"status": "reauth_required"}, "reconnect")])
def test_stale_and_expired_sign_ins_are_flagged(pg_conn, org_id, member_id, minutes_ago, result, expected):
    connector = _connector(pg_conn, org_id, _project(pg_conn, org_id, "Alpha"))
    _run(pg_conn, org_id, connector, "succeeded", minutes_ago, result)
    (source,) = mcp_source_health.source_health(pg_conn, org_id, member_id)["sources"]
    assert source["state"] == expected and source["evidence_may_be_incomplete"]


def test_a_source_that_never_ran_and_a_switched_off_one_are_not_trusted(pg_conn, org_id, member_id):
    _connector(pg_conn, org_id, _project(pg_conn, org_id, "Alpha"))
    assert mcp_source_health.source_health(pg_conn, org_id, member_id)["sources"][0]["state"] == "never"
    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    health = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert health["sources"][0]["state"] == "off" and health["evidence_complete"] is False


def test_another_organizations_connectors_and_runs_never_count(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    theirs = _connector(pg_conn, other, _project(pg_conn, other, "Theirs"))
    _run(pg_conn, other, theirs, "failed", 5, error="boom")
    health = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert health["sources"] == [] and "Theirs" not in json.dumps(health)


def test_a_project_manager_learns_nothing_about_other_projects_or_organization_wide_channels(pg_conn, org_id):
    manager = _user(pg_conn, org_id, "pm@example.com", portfolio=False)
    leader = _user(pg_conn, org_id, "lead@example.com")
    mine, hidden = _project(pg_conn, org_id, "Mine"), _project(pg_conn, org_id, "Hidden Merger")
    set_project_member(pg_conn, org_id, mine, manager, "manager")
    ok, bad, channel = (_connector(pg_conn, org_id, mine), _connector(pg_conn, org_id, hidden),
                        _connector(pg_conn, org_id, None, "slack_signal", "signal"))
    _run(pg_conn, org_id, ok, "succeeded", 5)
    _run(pg_conn, org_id, bad, "failed", 5, error="HTTP 500")
    _run(pg_conn, org_id, channel, "failed", 5, error="not_in_channel")

    seen = mcp_source_health.source_health(pg_conn, org_id, manager)
    assert [s["project"] for s in seen["sources"]] == ["Mine"]
    assert seen["evidence_complete"] is True and seen["warning"] is None  # the hidden failures do not leak through the verdict
    assert "Hidden" not in json.dumps(seen)
    everything = mcp_source_health.source_health(pg_conn, org_id, leader)
    assert everything["sources_checked"] == 3 and everything["sources_needing_attention"] == 2


def test_only_your_own_email_and_calendar_are_listed(pg_conn, org_id, member_id):
    other = _user(pg_conn, org_id, "other@example.com")
    mine = str(pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id", (member_id,)).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'microsoft', 'x')", (other,))
    _run(pg_conn, org_id, mine, "succeeded", 10, {"pulled": 1}, job="email_pull")
    sources = mcp_source_health.source_health(pg_conn, org_id, member_id)["sources"]
    assert [s["source"] for s in sources] == ["Google email (yours)"]
    assert mcp_source_health.source_health(pg_conn, org_id, member_id, project_id=str(_project(pg_conn, org_id, "P")))["sources"] == []


def test_findings_and_project_status_carry_the_warning(pg_conn, org_id, member_id):
    project = _project(pg_conn, org_id, "Alpha")
    connector = _connector(pg_conn, org_id, project)
    _run(pg_conn, org_id, connector, "failed", 5, error="HTTP 403")

    attention = what_needs_attention(pg_conn, org_id, member_id)
    assert attention["source_health"]["evidence_complete"] is False
    assert attention["source_health"]["sources_needing_attention"][0]["reason"].startswith("Insufficient access")
    status = get_project_status(pg_conn, org_id, "Alpha", member_id)
    assert status["source_health"]["warning"] and status["source_health"]["sources_needing_attention"][0]["project"] == "Alpha"


def test_the_assistant_can_ask_directly(pg_conn, org_id, member_id):
    @contextmanager
    def connect():
        yield pg_conn
    server = build_server(connect=connect, identity=lambda: (org_id, member_id, frozenset({"read"})))
    result = json.loads(asyncio.run(server.call_tool("get_source_health", {})).content[0].text)
    assert result["evidence_complete"] is False and "sources" in result
    assert [r["tool"] for r in pg_conn.execute("SELECT tool FROM mcp_audit_events").fetchall()] == ["get_source_health"]


def test_after_several_failures_the_assistant_is_told_checks_are_less_frequent(pg_conn, org_id, member_id):
    connector = _connector(pg_conn, org_id, _project(pg_conn, org_id, "Alpha"))
    _run(pg_conn, org_id, connector, "failed", 20, error="HTTP 401 token expired")
    (once,) = mcp_source_health.source_health(pg_conn, org_id, member_id)["sources"]
    assert "less often" not in once["reason"]
    for minutes_ago in (15, 10, 5):
        _run(pg_conn, org_id, connector, "failed", minutes_ago, error="HTTP 401 token expired")
    (source,) = mcp_source_health.source_health(pg_conn, org_id, member_id)["sources"]
    assert source["reason"].startswith("The sign-in was rejected") and source["reason"].endswith("retrying less often until this is fixed.")
