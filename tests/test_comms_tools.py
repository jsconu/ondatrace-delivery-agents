import pytest

from pmo_agents.comms_agent import guardrails, tools
from pmo_agents.comms_agent.agent import CommsRunContext, run_comms_draft
from pmo_agents.connectors.tools import mark_draft_approved, reject_draft
from pmo_agents.entitlements import grant_entitlement
from tests.fixtures.comms_fixtures import (
    seed_comms_draft,
    seed_issue_log_row,
    seed_risk_register_row,
    seed_status_report_row,
)


@pytest.fixture()
def comms_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "comms")
    return org_id


def _project(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


class _RaisesIfCalledLLMClient:
    def send(self, system, messages, tools):
        raise AssertionError("llm_client.send should never be called for a missing-data short-circuit")


def test_fetch_source_records_resolves_status_and_risk(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(pg_conn, project_id)
    risk_id = seed_risk_register_row(pg_conn, project_id)

    records = tools.fetch_source_records(
        pg_conn,
        [{"source_type": "status", "source_id": status_id}, {"source_type": "risk", "source_id": risk_id}],
    )
    assert len(records) == 2
    types = {r["source_type"] for r in records}
    assert types == {"status", "risk"}


def test_fetch_source_records_resolves_issue(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    issue_id = seed_issue_log_row(pg_conn, project_id, issue_description="Task reopened repeatedly.")

    records = tools.fetch_source_records(pg_conn, [{"source_type": "issue", "source_id": issue_id}])
    assert len(records) == 1
    assert records[0]["source_type"] == "issue"
    assert records[0]["issue_description"] == "Task reopened repeatedly."


def test_fetch_stakeholder_influence_returns_only_assessed_ordered_high_first(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, influence_level) "
        "VALUES (%s, 'Bob', 'Engineer', 'low'), (%s, 'Alice', 'VP Sales', 'high'), "
        "(%s, 'Carol', 'Analyst', NULL)",
        (project_id, project_id, project_id),
    )

    influence = tools.fetch_stakeholder_influence(pg_conn, project_id)
    assert [s["name"] for s in influence] == ["Alice", "Bob"]  # high before low, Carol excluded


def test_fetch_stakeholder_influence_empty_when_none_assessed(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role) VALUES (%s, 'Bob', 'Engineer')",
        (project_id,),
    )
    assert tools.fetch_stakeholder_influence(pg_conn, project_id) == []


def test_fetch_stakeholder_influence_empty_when_project_id_is_none(pg_conn):
    assert tools.fetch_stakeholder_influence(pg_conn, None) == []


def test_fetch_highest_project_influence_level_returns_the_highest(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, influence_level) "
        "VALUES (%s, 'Bob', 'Engineer', 'low'), (%s, 'Alice', 'VP Sales', 'high')",
        (project_id, project_id),
    )
    assert tools.fetch_highest_project_influence_level(pg_conn, project_id) == "high"


def test_fetch_comms_draft_history_returns_all_drafts_oldest_first(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    d1 = seed_comms_draft(pg_conn, project_id=project_id, org_id=org_id, draft_text="First draft")
    d2 = seed_comms_draft(pg_conn, project_id=project_id, org_id=org_id, draft_text="Second draft", approval_status="approved")
    # Both inserts share one transaction's now(), so created_at ties -- backdate d1 explicitly to
    # make the ordering assertion deterministic rather than relying on incidental tie-breaking.
    pg_conn.execute("UPDATE comms_drafts SET created_at = now() - interval '1 hour' WHERE id = %s", (d1,))

    history = tools.fetch_comms_draft_history(pg_conn, project_id)
    assert [str(h["id"]) for h in history] == [d1, d2]
    assert [h["draft_text"] for h in history] == ["First draft", "Second draft"]


def test_fetch_comms_draft_history_empty_for_project_with_none(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    assert tools.fetch_comms_draft_history(pg_conn, project_id) == []


def test_fetch_highest_project_influence_level_none_when_none_assessed(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role) VALUES (%s, 'Bob', 'Engineer')",
        (project_id,),
    )
    assert tools.fetch_highest_project_influence_level(pg_conn, project_id) is None


def test_fetch_source_records_partial_resolution_omits_bogus_ids(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(pg_conn, project_id)
    bogus_id = "00000000-0000-0000-0000-000000000000"

    records = tools.fetch_source_records(
        pg_conn,
        [{"source_type": "status", "source_id": status_id}, {"source_type": "status", "source_id": bogus_id}],
    )
    assert len(records) == 1


def test_fetch_source_records_all_bogus_returns_empty(pg_conn):
    bogus_id = "00000000-0000-0000-0000-000000000000"
    records = tools.fetch_source_records(pg_conn, [{"source_type": "status", "source_id": bogus_id}])
    assert records == []


def test_missing_data_short_circuit_never_calls_llm(pg_conn, comms_entitled_org_id):
    bogus_id = "00000000-0000-0000-0000-000000000000"
    result = run_comms_draft(
        pg_conn, comms_entitled_org_id, [{"source_type": "status", "source_id": bogus_id}],
        "internal_team", llm_client=_RaisesIfCalledLLMClient(),
    )
    assert result["drafted"] is False

    count = pg_conn.execute("SELECT count(*) AS n FROM orchestration_log WHERE event_type = 'comms_missing_data'").fetchone()["n"]
    assert count == 1


def test_save_draft_double_write_guard(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    records = tools.fetch_source_records(pg_conn, [{"source_type": "status", "source_id": status_id}])
    ctx = CommsRunContext(
        org_id=org_id, project_id=project_id, audience="internal_team",
        source_refs=[{"source_type": "status", "source_id": status_id}], source_records=records,
        style_config={}, requires_ack=guardrails.requires_severity_acknowledgment(records),
    )

    first = tools.save_draft(pg_conn, ctx, {"draft_text": "First draft"})
    assert first["saved"] is True
    second = tools.save_draft(pg_conn, ctx, {"draft_text": "Second draft"})
    assert "error" in second

    count = pg_conn.execute("SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)).fetchone()["n"]
    assert count == 1


def test_fallback_draft_built_from_requires_ack_not_model_prose(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track")
    records = tools.fetch_source_records(pg_conn, [{"source_type": "status", "source_id": status_id}])
    requires_ack = guardrails.requires_severity_acknowledgment(records)
    ctx = CommsRunContext(
        org_id=org_id, project_id=project_id, audience="internal_team",
        source_refs=[{"source_type": "status", "source_id": status_id}], source_records=records,
        style_config={}, requires_ack=requires_ack,
    )

    result = tools.save_fallback_draft(pg_conn, ctx)
    assert result["saved"] is True

    row = pg_conn.execute("SELECT draft_text, approval_status FROM comms_drafts WHERE id = %s", (result["draft_id"],)).fetchone()
    assert row["approval_status"] == "draft"
    assert "off_track" in row["draft_text"]


def test_update_draft_text_succeeds_while_draft(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="original text")

    result = tools.update_draft_text(pg_conn, draft_id, "edited text")
    assert result == {"updated": True}

    row = pg_conn.execute("SELECT draft_text FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row["draft_text"] == "edited text"


def test_update_draft_text_fails_once_approved(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="original text")
    mark_draft_approved(pg_conn, org_id, draft_id)

    result = tools.update_draft_text(pg_conn, draft_id, "edited text")
    assert result == {"updated": False}

    row = pg_conn.execute("SELECT draft_text FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row["draft_text"] == "original text"  # unchanged


def test_update_draft_text_fails_once_rejected(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="original text")
    reject_draft(pg_conn, org_id, draft_id)

    result = tools.update_draft_text(pg_conn, draft_id, "edited text")
    assert result == {"updated": False}


def test_fetch_customer_contacts_returns_only_flagged_stakeholders(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, is_customer_contact) "
        "VALUES (%s, 'Alice', 'Account Manager', true), (%s, 'Bob', 'Engineer', false)",
        (project_id, project_id),
    )

    contacts = tools.fetch_customer_contacts(pg_conn, project_id)
    assert len(contacts) == 1
    assert contacts[0]["name"] == "Alice"


def test_fetch_customer_contacts_empty_when_none_flagged(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role) VALUES (%s, 'Bob', 'Engineer')",
        (project_id,),
    )
    assert tools.fetch_customer_contacts(pg_conn, project_id) == []


def test_fetch_customer_contacts_empty_when_project_id_is_none(pg_conn):
    assert tools.fetch_customer_contacts(pg_conn, None) == []
