import pytest
from fastapi.testclient import TestClient

from webapp.auth import get_current_user
from webapp.deps import get_db, get_stripe_client
from webapp.main import app


@pytest.fixture()
def operator_client(pg_conn, test_user, fake_stripe_client):
    """Mirrors test_admin_analytics_routes.py's own operator_client exactly."""
    operator_user = {**test_user, "is_operator": True}

    def _override_get_db():
        yield pg_conn

    def _override_get_current_user():
        return operator_user

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_run(conn, job_name, status, org_id=None, error=None):
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES (%s, %s, %s, %s, now(), now(), %s)",
        (job_name, org_id or "global", org_id, status, error),
    )


def test_non_operator_gets_403_on_the_jobs_page(client):
    resp = client.get("/admin/jobs")
    assert resp.status_code == 403


def test_operator_sees_org_automation_status_failures_and_recent_runs(operator_client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET automation_enabled = true, timezone = 'America/Denver' WHERE id = %s", (org_id,))
    _seed_run(pg_conn, "project_cycle", "succeeded", org_id=org_id)
    _seed_run(pg_conn, "signal_scan", "failed", org_id=org_id, error="boom")
    _seed_run(pg_conn, "prune_job_runs", "succeeded", org_id=None)  # a global maintenance job: no org

    resp = operator_client.get("/admin/jobs")

    assert resp.status_code == 200
    assert ">on<" in resp.text and "America/Denver" in resp.text
    assert "signal_scan" in resp.text and "boom" in resp.text
    assert "prune_job_runs" in resp.text and resp.text.count("—") >= 1  # the org-less run shows "—"


def test_the_status_filter_narrows_recent_runs(operator_client, pg_conn, org_id):
    _seed_run(pg_conn, "project_cycle", "succeeded", org_id=org_id)
    _seed_run(pg_conn, "signal_scan", "failed", org_id=org_id, error="boom")

    only_failed = operator_client.get("/admin/jobs?status=failed")

    assert "signal_scan" in only_failed.text
    assert "project_cycle" not in only_failed.text


def test_failure_counts_only_include_the_last_24_hours(operator_client, pg_conn, org_id):
    """The failure-counts summary is time-windowed; the recent-runs table below it is not (it's
    just the most recent 100 regardless of age), so this checks the summary section specifically."""
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES ('old_job', %s, %s, 'failed', now() - interval '2 days', now() - interval '2 days', 'old')",
        (org_id, org_id),
    )
    _seed_run(pg_conn, "recent_job", "failed", org_id=org_id, error="fresh")

    resp = operator_client.get("/admin/jobs")
    failures_section = resp.text.split("Recent runs")[0]

    assert "recent_job" in failures_section and "old_job" not in failures_section


def test_operator_sees_each_orgs_ai_use_and_estimated_cost(operator_client, pg_conn, org_id, monkeypatch):
    from pmo_agents.config import settings
    from pmo_agents.llm_usage import record_on_demand
    from pmo_agents.worker.limits import set_limits

    monkeypatch.setattr(settings, "llm_input_usd_per_million_tokens", 3.0)
    monkeypatch.setattr(settings, "llm_output_usd_per_million_tokens", 15.0)
    set_limits(pg_conn, org_id, monthly_budget_usd=4)
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('project_cycle', %s, %s, 'succeeded', now(), now(), %s)",
        (org_id, org_id, '{"llm": {"calls": 3, "input_tokens": 1000000, "output_tokens": 0}}'),
    )
    record_on_demand(pg_conn, org_id, 0, 100000)

    resp = operator_client.get("/admin/jobs")

    assert "AI use by org (last 30 days)" in resp.text
    # 1M input tokens at $3 plus 100K output tokens at $15 per million.
    assert "$4.50" in resp.text and "1,000,000 / 100,000" in resp.text
    assert "200 calls" in resp.text
    assert "$4 <span" in resp.text and ">over<" in resp.text   # a $4 budget, $4.50 spent
