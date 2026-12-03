from contextlib import contextmanager
from urllib.parse import unquote

import pytest

from pmo_agents import db, llm_usage
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import LLMTurnResult
from pmo_agents.worker.limits import set_limits
from tests.fixtures.portfolio_fixtures import seed_project
from webapp import deps
from tests.webapp.conftest import _NoCommitConnProxy


@pytest.fixture()
def capped_ai(monkeypatch, pg_conn, org_id):
    class Vendor:
        calls = 0
        def send(self, *args, **kwargs):
            self.calls += 1
            return LLMTurnResult(text="ok", tool_calls=[], stop_reason="end_turn", raw_content=[])
    vendor = Vendor()
    monkeypatch.setattr(deps, "default_client", lambda: vendor)
    @contextmanager
    def same_conn():
        yield _NoCommitConnProxy(pg_conn)
    monkeypatch.setattr(db, "get_conn", same_conn)
    set_limits(pg_conn, org_id, monthly_budget_usd=0.01)
    llm_usage.record_on_demand(pg_conn, org_id, 1000000, 0)
    return vendor


def test_intake_and_global_help_show_budget_message_without_vendor_calls(client, pg_conn, org_id, capped_ai):
    grant_entitlement(pg_conn, org_id, "intake")
    for path in [f"/orgs/{org_id}/intake/new", "/help"]:
        response = client.post(path, data={"message": "Please help"}, follow_redirects=False)
        assert response.status_code == 303
        assert "AI spending limit has been reached" in unquote(response.headers["location"])
    assert capped_ai.calls == 0
    assert client.get(f"/orgs/{org_id}/today").status_code == 200


def test_manual_confirmation_survives_paused_optional_ai(client, pg_conn, org_id, capped_ai):
    grant_entitlement(pg_conn, org_id, "project_signals")
    project = seed_project(pg_conn, org_id, "Manual confirmation", status="draft")
    message = pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Delivery depends on the vendor. The vendor is late.') RETURNING id", (org_id,)).fetchone()["id"]
    pg_conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (project, message))
    response = client.post(f"/orgs/{org_id}/projects/{project}/confirm-discovery", data={"project_name": "Confirmed manually"}, follow_redirects=False)
    assert response.status_code == 303
    assert "AI spending limit has been reached" in unquote(response.headers["location"])
    assert pg_conn.execute("SELECT status FROM projects WHERE id = %s", (project,)).fetchone()["status"] == "finalized"
    assert capped_ai.calls == 0


def test_automation_page_shows_usage_and_today_shows_a_quiet_line_when_paused(client, pg_conn, org_id, monkeypatch):
    from pmo_agents import llm_router
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "server_ai_enabled", True)
    monkeypatch.setattr(llm_router, "simulated", lambda: False)
    set_limits(pg_conn, org_id, monthly_budget_usd=0.01)
    llm_usage.record_on_demand(pg_conn, org_id, 1000000, 0)
    page = client.get(f"/orgs/{org_id}/automation")
    assert page.status_code == 200 and "AI usage" in page.text and "Last 30 days" in page.text
    assert "this month" not in page.text.lower().split("ai usage")[1].split("timezone")[0]
    from pmo_agents import usage_meter
    usage_meter._CACHE.clear()
    today = client.get(f"/orgs/{org_id}/today")
    assert today.status_code == 200 and "AI spending limit was reached" in today.text
