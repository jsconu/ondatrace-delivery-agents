from uuid import uuid4

import pytest

from pmo_agents import jira_date_checks, mcp_server
from pmo_agents.config import settings
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.project_members import set_project_member
from tests.test_decision_diffusion import approved_change
from tests.test_decision_followthrough_freshness import _connect_source


def test_recording_reply_preserves_stale_source_warning(pg_conn, org_id, member_id, monkeypatch):
    project, _, task, _, _ = approved_change(pg_conn, org_id, confirm=False)
    _connect_source(pg_conn, org_id, project, task, failing=True)
    refresh_decision_impacts(pg_conn, org_id)
    set_project_member(pg_conn, org_id, project, member_id, "manager")
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    monkeypatch.setattr(settings, "mcp_decide_org_ids", org_id)
    finding = str(pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s", (org_id,)).fetchone()["id"])
    check = mcp_server.get_attention_item(pg_conn, org_id, member_id, "finding", finding, "schedule")["jira_date_check"]
    jira_date_checks.record_reply(pg_conn, org_id, member_id, finding, check["comparison"], "approved",
                                  "Morgan confirmed; Jira still needs updating.", str(uuid4()))
    row = pg_conn.execute("SELECT headline,status FROM portfolio_findings WHERE id=%s", (finding,)).fetchone()
    assert row["headline"] == "Can't check API-1: Jira is out of date"
    assert row["status"] == "open"
    check = mcp_server.get_attention_item(pg_conn, org_id, member_id, "finding", finding, "schedule")["jira_date_check"]
    assert check["status"].endswith("Jira update pending")
    assert check["reply_note"] == "Morgan confirmed; Jira still needs updating."


def test_ticket_reply_and_fresh_jira_read_close_only_the_matching_difference(pg_conn, org_id, member_id, monkeypatch):
    conn = pg_conn
    project, _, task, _, _ = approved_change(conn, org_id, confirm=False)
    finding = str(conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s", (org_id,)).fetchone()["id"])
    set_project_member(conn, org_id, project, member_id, "manager")
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    monkeypatch.setattr(settings, "mcp_decide_org_ids", org_id)
    def read():
        return mcp_server.get_attention_item(conn, org_id, member_id, "finding", finding, "schedule")
    view = read()
    check = view["jira_date_check"]
    assert check["ticket"] == "API-1" and not view["owned_forecasts"]
    assert check["jira_date"] in check["body"] and check["approved_date"] in check["body"] and check["url"] in check["body"]
    request = str(uuid4())
    with pytest.raises(ValueError, match="dates or finding changed"):
        jira_date_checks.record_reply(conn,org_id,member_id,finding,"old comparison","approved","Morgan confirmed.",request)
    for _ in range(2):
        jira_date_checks.record_reply(conn,org_id,member_id,finding,check["comparison"],"approved","Morgan confirmed.",request)
    assert read()["jira_date_check"]["status"].endswith("Jira update pending")
    assert conn.execute("SELECT count(*) AS n FROM jira_date_replies WHERE finding_id=%s",(finding,)).fetchone()["n"] == 1
    connector = create_org_connector(conn,org_id,project,"jira_cloud_ppm","ppm",config={},credentials={})
    conn.execute("UPDATE task_sources SET external_source=%s, observed_values=jsonb_set(observed_values,'{due_date}',%s::jsonb),"
                 "observed_at=clock_timestamp() WHERE task_id=%s AND source='jira'",(connector,'"2026-10-20"',task))
    refresh_decision_impacts(conn,org_id)
    assert read()["status"] == "open"  # Connector has never successfully synced.
    monkeypatch.setattr("pmo_agents.portfolio_intelligence.decision_diffusion._sources_behind",lambda *args:{})
    refresh_decision_impacts(conn,org_id)
    assert read()["status"] == "resolved"
    conn.execute("UPDATE task_sources SET observed_values=jsonb_set(observed_values,'{due_date}',%s::jsonb),"
                 "observed_at=clock_timestamp() WHERE task_id=%s AND source='jira'",('"2026-10-01"',task))
    refresh_decision_impacts(conn,org_id)
    reopened = read()
    assert reopened["status"] == "open" and reopened["jira_date_check"]["status"] == "Awaiting confirmation"
    assert reopened["jira_date_check"]["comparison"] != check["comparison"]
    jira_date_checks.record_reply(conn,org_id,member_id,finding,reopened["jira_date_check"]["comparison"],
                                  "explained","Morgan confirmed these dates are intentionally different.",str(uuid4()))
    assert read()["status"] == "resolved"
