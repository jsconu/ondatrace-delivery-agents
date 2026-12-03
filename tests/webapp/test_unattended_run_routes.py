"""Pages for the unattended-run work: "Check now" on Industry watch queues a check for the worker
and shows how it went, and the Owner's Automation page lists what's wrong with their org's runs."""

import json

from pmo_agents.industry_watch import tools

JOB = tools.REQUESTED_CHECK_JOB


def _project(conn, org_id):
    conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal 2.0', 'finalized')", (org_id,))


def _enable(conn, org_id, enabled=True):
    tools.save_profile(conn, org_id, enabled, {"industry": "Healthcare software"})


def _requested(pg_conn, org_id):
    return tools.check_state(pg_conn, org_id)["requested_at"]


def test_check_now_queues_and_the_page_says_it_is_on_its_way(client, pg_conn, org_id):
    _enable(pg_conn, org_id)

    response = client.post(f"/orgs/{org_id}/industry/run", follow_redirects=False)

    assert response.status_code == 303 and "error" not in response.headers["location"]
    assert _requested(pg_conn, org_id) is not None
    page = client.get(f"/orgs/{org_id}/industry").text
    assert "Checking now" in page and "Checking…" in page


def test_check_now_needs_the_watch_on_and_respects_the_cooldown(client, pg_conn, org_id):
    response = client.post(f"/orgs/{org_id}/industry/run", follow_redirects=False)
    assert "Turn%20industry%20watch%20on%20first" in response.headers["location"]

    _enable(pg_conn, org_id)
    tools.mark_run(pg_conn, org_id)
    response = client.post(f"/orgs/{org_id}/industry/run", follow_redirects=False)
    assert "checked%20in%20the%20last" in response.headers["location"]
    assert _requested(pg_conn, org_id) is None


def test_the_page_shows_how_the_last_requested_check_ended(client, pg_conn, org_id):
    _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES (%s, %s, %s, 'failed', now(), now(), 'RuntimeError: boom')",
        (JOB, org_id, org_id),
    )

    page = client.get(f"/orgs/{org_id}/industry").text

    assert "The last check didn&#39;t finish" in page or "The last check didn't finish" in page


def test_the_owner_automation_page_lists_problems(client, pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('portfolio_cycle', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (org_id, org_id, json.dumps({"comms": "failed"})),
    )

    page = client.get(f"/orgs/{org_id}/automation").text

    assert "Needs attention" in page and "comms step failed" in page


def test_owners_see_what_industry_checks_cost(client, pg_conn, org_id):
    _enable(pg_conn, org_id)
    llm = {"calls": 2, "input_tokens": 0, "output_tokens": 0, "web_searches": 8}
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('industry_watch', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (org_id, org_id, json.dumps({"items": 1, "llm": llm})),
    )

    page = client.get(f"/orgs/{org_id}/industry").text

    assert "Last 30 days: 1 check, 8 web searches, about $0.08 in AI usage." in page


import pytest


@pytest.fixture(autouse=True)
def _purchased_industry_insights(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
