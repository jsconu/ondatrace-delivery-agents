from uuid import uuid4

import pytest

from fastapi import Depends, Request
from fastapi.testclient import TestClient

from webapp.auth import get_current_user, on_user_resolved
from webapp.deps import get_db
from webapp.main import app


@pytest.fixture()
def operator_client(pg_conn, test_user):
    def database():
        yield pg_conn

    def current_user(request: Request, conn=Depends(get_db)):
        return on_user_resolved(request, conn, {**test_user, "is_operator": True})

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = current_user
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path", [
    "/admin/customers",
    f"/admin/customers/people/{uuid4()}",
    f"/admin/customers/accounts/{uuid4()}",
])
def test_team_owner_cannot_use_operator_directory(client, path):
    assert client.get(path).status_code == 403


def test_team_admin_cannot_use_operator_directory(member_client, pg_conn, org_id, member_user):
    pg_conn.execute(
        "UPDATE user_orgs SET is_admin = true WHERE org_id = %s AND user_id = %s",
        (org_id, member_user["id"]),
    )
    assert member_client.get("/admin/customers").status_code == 403


def test_operator_can_follow_customer_to_team_and_see_owners(
    operator_client, pg_conn, test_user, org_id,
):
    response = operator_client.get("/admin/customers", params={"q": test_user["email"]})
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert f'/admin/customers/people/{test_user["id"]}' in response.text
    person = operator_client.get(f'/admin/customers/people/{test_user["id"]}')
    assert person.status_code == 200
    assert f"/admin/customers/accounts/{org_id}" in person.text
    team = operator_client.get(f"/admin/customers/accounts/{org_id}")
    assert team.status_code == 200
    assert test_user["email"] in team.text
    assert "Owner" in team.text
    assert "password_hash" not in team.text


def test_search_by_team_name_and_billing_customer_id(operator_client, pg_conn, test_user, org_id):
    pg_conn.execute(
        "UPDATE orgs SET stripe_customer_id = 'cus_directory_example' WHERE id = %s", (org_id,),
    )
    people = operator_client.get("/admin/customers", params={"q": "Test Org"})
    assert test_user["email"] in people.text
    accounts = operator_client.get(
        "/admin/customers", params={"view": "accounts", "q": "cus_directory_example"},
    )
    assert "Test Org" in accounts.text
    assert "Paid" not in accounts.text


def test_wildcards_are_literal_and_html_is_escaped(operator_client, pg_conn):
    pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s)",
        ('percent%<img src=x onerror=alert(1)>@example.com', 'secret-password-hash'),
    )
    response = operator_client.get("/admin/customers", params={"q": "%"})
    assert response.status_code == 200
    assert "1 matching customers" in response.text
    assert "&lt;img" in response.text
    assert "<img src=x" not in response.text
    assert "secret-password-hash" not in response.text
    assert "No matches" in operator_client.get(
        "/admin/customers", params={"q": "' OR 1=1 --"},
    ).text


def test_account_search_uses_contact_and_includes_ownerless_teams(
    operator_client, pg_conn, test_user, org_id,
):
    pg_conn.execute("INSERT INTO orgs (name) VALUES ('Unassigned directory team')")
    found = operator_client.get("/admin/customers", params={"view": "accounts", "q": test_user["email"]})
    assert "Test Org" in found.text
    ownerless = operator_client.get("/admin/customers", params={"view": "accounts", "q": "Unassigned"})
    assert "Unassigned directory team" in ownerless.text


def test_pagination_preserves_search_and_bounds_results(operator_client, pg_conn):
    pg_conn.execute(
        """INSERT INTO users (email, password_hash)
           SELECT 'directory-page-' || lpad(n::text, 3, '0') || '@example.com', 'unused'
           FROM generate_series(1, 51) AS n""",
    )
    response = operator_client.get("/admin/customers", params={"q": "directory-page-"})
    assert "51 matching customers" in response.text
    assert "directory-page-050@" in response.text
    assert "directory-page-051@" not in response.text
    assert "q=directory-page-" in response.text and "page=2" in response.text
    second = operator_client.get("/admin/customers", params={"q": "directory-page-", "page": 2})
    assert "directory-page-051@" in second.text
    assert "directory-page-001@" not in second.text


@pytest.mark.parametrize("params", [{"page": 0}, {"page": -1}, {"view": "invalid"}, {"q": "x" * 201}])
def test_invalid_directory_queries_are_rejected(operator_client, params):
    assert operator_client.get("/admin/customers", params=params).status_code == 422


def test_missing_records_return_404(operator_client):
    assert operator_client.get(f"/admin/customers/people/{uuid4()}").status_code == 404
    assert operator_client.get(f"/admin/customers/accounts/{uuid4()}").status_code == 404


def test_operator_navigation_and_analytics_link(operator_client):
    operator = operator_client.get("/admin/customers")
    assert 'aria-label="Operator"' in operator.text
    assert 'href="/admin/analytics"' in operator.text


def test_operator_navigation_is_hidden_from_team_owner(client):
    assert 'aria-label="Operator"' not in client.get("/orgs").text


def test_account_page_shows_operational_counts_without_content(operator_client, pg_conn, test_user, org_id):
    from pmo_agents import llm_router
    from pmo_agents.config import settings
    pg_conn.execute(
        "INSERT INTO support_cases (org_id, reporter_id, request_id, summary, description, priority, channel, created_at, "
        "first_response_due_at, needs_reply_since, response_due_at) "
        "VALUES (%s, %s, gen_random_uuid(), 'SECRET SUMMARY', 'secret body', 'normal', 'web', now() - interval '3 days', "
        "now() - interval '2 days', now() - interval '3 days', now() - interval '2 days')",
        (org_id, test_user["id"]),
    )
    page = operator_client.get(f"/admin/customers/accounts/{org_id}")
    assert page.status_code == 200 and "Operations" in page.text
    assert "1 open, 1 waiting for us, 1 overdue" in page.text
    assert "SECRET SUMMARY" not in page.text and "secret body" not in page.text


def test_account_page_counts_connectors_whose_latest_check_failed(operator_client, pg_conn, org_id):
    from tests.fixtures.portfolio_fixtures import seed_project
    pid = seed_project(pg_conn, org_id, "Launch")
    cid = str(pg_conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category) "
        "VALUES (%s, %s, 'jira', 'ppm') RETURNING id", (org_id, pid)).fetchone()["id"])
    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES ('connector_sync', %s, %s, 'failed', now(), now(), 'boom')", (cid, org_id))
    page = operator_client.get(f"/admin/customers/accounts/{org_id}")
    assert "1 enabled of 1; 1 failing, expired or stale" in page.text
    assert "boom" not in page.text
