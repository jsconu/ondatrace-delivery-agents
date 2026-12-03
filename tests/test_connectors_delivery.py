import pytest

from pmo_agents.connectors import tools
from pmo_agents.connectors.delivery import send_comms_draft
from pmo_agents.connectors.errors import DraftNotApprovedError
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


def test_send_comms_draft_fails_closed_while_unapproved(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, approval_status="draft")

    with pytest.raises(DraftNotApprovedError):
        send_comms_draft(pg_conn, org_id, draft_id, connector_id)

    count = pg_conn.execute("SELECT count(*) AS n FROM comms_deliveries WHERE draft_id = %s", (draft_id,)).fetchone()["n"]
    assert count == 0


def test_send_comms_draft_succeeds_once_approved_and_records_delivery(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_comms", "comms",
        config={"channel_by_audience": {"internal_team": "#team-updates"}},
    )
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, audience="internal_team", draft_text="Status is on track.")

    tools.mark_draft_approved(pg_conn, org_id, draft_id)
    result = send_comms_draft(pg_conn, org_id, draft_id, connector_id)

    assert result["sent"] is True
    assert result["error"] is None
    assert result["external_message_id"] == "fake-msg-1"

    row = pg_conn.execute(
        "SELECT delivery_status, channel, external_message_id FROM comms_deliveries WHERE id = %s",
        (result["delivery_id"],),
    ).fetchone()
    assert row["delivery_status"] == "sent"
    assert row["channel"] == "#team-updates"  # resolved from channel_by_audience, not hardcoded
    assert row["external_message_id"] == "fake-msg-1"


def test_send_comms_draft_explicit_channel_overrides_config_mapping(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_comms", "comms",
        config={"channel_by_audience": {"internal_team": "#team-updates"}},
    )
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, audience="internal_team")
    tools.mark_draft_approved(pg_conn, org_id, draft_id)

    result = send_comms_draft(pg_conn, org_id, draft_id, connector_id, channel="#override-channel")

    row = pg_conn.execute(
        "SELECT channel FROM comms_deliveries WHERE id = %s", (result["delivery_id"],)
    ).fetchone()
    assert row["channel"] == "#override-channel"


def test_send_comms_draft_via_real_mcp_server(pg_conn, org_id):
    """End-to-end through a real MCP subprocess (Phase 45) -- no mocking, proving the whole path
    (real handshake -> real tool call -> JSON parse -> comms_deliveries row) at once."""
    import sys

    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "mcp_comms", "comms",
        config={"command": sys.executable, "args": ["-m", "pmo_agents.connectors.demo_mcp_server"]},
    )
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="Real MCP delivery test.")
    tools.mark_draft_approved(pg_conn, org_id, draft_id)

    result = send_comms_draft(pg_conn, org_id, draft_id, connector_id, channel="#demo")

    assert result["sent"] is True
    assert result["external_message_id"].startswith("demo-msg-")

    row = pg_conn.execute(
        "SELECT delivery_status, external_message_id FROM comms_deliveries WHERE id = %s",
        (result["delivery_id"],),
    ).fetchone()
    assert row["delivery_status"] == "sent"
    assert row["external_message_id"].startswith("demo-msg-")


def test_send_comms_draft_via_slack_comms_connector(pg_conn, org_id, monkeypatch):
    """Real registry path (connector_type="slack_comms") via the monkeypatch seam described in
    Phase 50's own flagged test-coverage gap (registry.get_connector's fixed 2-arg factory never
    passes a slack_client kwarg, so SlackCommsConnector would otherwise build a real RealSlackClient())."""
    from pmo_agents.connectors import slack_adapter
    from tests.fixtures.slack_fixtures import FakeSlackClient

    fake = FakeSlackClient()
    monkeypatch.setattr(slack_adapter, "RealSlackClient", lambda: fake)

    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C_GENERAL"}, credentials={"bot_token": "xoxb-fake"},
    )
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="Real Slack delivery test.")
    tools.mark_draft_approved(pg_conn, org_id, draft_id)

    result = send_comms_draft(pg_conn, org_id, draft_id, connector_id)

    assert result["sent"] is True
    assert fake.sent_messages[0]["text"] == "Real Slack delivery test."
    assert fake.sent_messages[0]["channel_id"] == "C_GENERAL"

    row = pg_conn.execute(
        "SELECT delivery_status, external_message_id FROM comms_deliveries WHERE id = %s",
        (result["delivery_id"],),
    ).fetchone()
    assert row["delivery_status"] == "sent"


def test_send_comms_draft_adapter_exception_recorded_as_failed_not_propagated(pg_conn, org_id, monkeypatch):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)
    tools.mark_draft_approved(pg_conn, org_id, draft_id)

    from pmo_agents.connectors.fake_adapter import FakeCommsConnector

    def _boom(self, channel, text):
        raise RuntimeError("delivery boom")

    monkeypatch.setattr(FakeCommsConnector, "send_message", _boom)

    result = send_comms_draft(pg_conn, org_id, draft_id, connector_id)

    assert result["sent"] is False
    assert "boom" in result["error"]

    row = pg_conn.execute(
        "SELECT delivery_status, error_detail FROM comms_deliveries WHERE id = %s", (result["delivery_id"],)
    ).fetchone()
    assert row["delivery_status"] == "failed"
    assert "boom" in row["error_detail"]
