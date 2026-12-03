from pmo_agents.workspace_discovery import refresh_workspace_discovery
from tests.fixtures.portfolio_fixtures import seed_project


def test_getting_started_redirect_lands_on_source_first_today(client, org_id):
    resp = client.get(f"/orgs/{org_id}/getting-started")
    assert resp.status_code == 200
    assert "Get set up" in resp.text
    assert "Connect a tool" in resp.text
    assert "Next badge" not in resp.text


def test_posting_a_message_creates_unreviewed_source_signal(client, pg_conn, org_id):
    resp = client.post(
        f"/orgs/{org_id}/suggestions",
        data={"source": "email", "author": "Jane", "body": "We should build a new reporting tool."},
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT source, author, body, status FROM inbox_messages WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    assert row["source"] == "email"
    assert row["author"] == "Jane"
    assert row["body"] == "We should build a new reporting tool."
    assert row["status"] == "new"


def test_discovered_work_surfaces_through_legacy_getting_started_url(client, pg_conn, org_id):
    source_url = "https://app.smartsheet.com/sheets/abc?rowId=42"
    msg = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body, source_url) "
        "VALUES (%s, 'smartsheet_signal', 'Portal rollout needs security and training coordination.', %s) RETURNING id",
        (org_id, source_url),
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO project_suggestions "
        "(org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, 'Customer Portal', 'The signal describes coordinated portal work.', 'open')",
        (org_id, msg["id"]),
    )
    refresh_workspace_discovery(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/getting-started")
    assert resp.status_code == 200
    assert "Ondatrace found work to organize" in resp.text
    assert "Customer Portal" in resp.text
    assert "Build draft from evidence" in resp.text
    assert source_url in resp.text
    assert "Open source" in resp.text


def test_dismissing_raw_signal_suggestion_updates_status(client, pg_conn, org_id):
    msg = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'body') RETURNING id",
        (org_id,),
    ).fetchone()
    suggestion = pg_conn.execute(
        "INSERT INTO project_suggestions "
        "(org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, 'Some Idea', 'rationale text', 'open') RETURNING id",
        (org_id, msg["id"]),
    ).fetchone()

    resp = client.post(f"/orgs/{org_id}/suggestions/{suggestion['id']}/dismiss")
    assert resp.status_code == 200
    status = pg_conn.execute(
        "SELECT status FROM project_suggestions WHERE id = %s", (suggestion["id"],)
    ).fetchone()["status"]
    assert status == "dismissed"


def test_dismiss_suggestion_from_other_org_404(client, pg_conn, org_id):
    other_org = pg_conn.execute(
        "INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id"
    ).fetchone()
    msg = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'body') RETURNING id",
        (other_org["id"],),
    ).fetchone()
    suggestion = pg_conn.execute(
        "INSERT INTO project_suggestions "
        "(org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, 'name', 'rationale', 'open') RETURNING id",
        (other_org["id"], msg["id"]),
    ).fetchone()

    resp = client.post(f"/orgs/{org_id}/suggestions/{suggestion['id']}/dismiss")
    assert resp.status_code == 404


def test_connected_org_signal_source_is_visible_from_sources(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    create_org_connector(
        pg_conn,
        org_id,
        None,
        "slack_signal",
        "signal",
        credentials={"team_name": "Acme Corp"},
        config={"channel_id": "C_WORK", "channel_name": "work-signals"},
        enabled=True,
    )

    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert "Acme Corp" in resp.text
    assert "Connected" in resp.text


def test_suggestions_redirects_to_getting_started(client, org_id):
    resp = client.get(f"/orgs/{org_id}/suggestions", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/getting-started"


def test_project_data_gaps_remain_secondary_source_setup(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    pg_conn.execute(
        "INSERT INTO tasks (project_id, title, status) VALUES (%s, %s, %s)",
        (project_id, "A task", "in_progress"),
    )

    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert "Data gaps" in resp.text
    assert "No budget is set yet" in resp.text
    assert "No hours have been logged yet" in resp.text
    assert "No milestones are scheduled yet" in resp.text



def test_smartsheet_source_tracer_connects_reads_and_preserves_native_link(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    from datetime import datetime, timezone
    from pmo_agents.connectors.base import ExternalComm, SignalBatch
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES

    class FakeSmartsheet:
        def __init__(self, config, credentials):
            assert config["sheet_id"] == "123"
            assert config["region"] == "us"
            assert credentials["access_token"] == "secret-read-token"

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            return SignalBatch([
                ExternalComm(
                    "9001@2026-10-01T02:00:00Z",
                    "laura@example.com",
                    "Smartsheet: Customer Launch Plan\nTask: SSO cutover\nStatus: At Risk",
                    datetime(2026, 10, 1, 2, tzinfo=timezone.utc),
                    source_url="https://app.smartsheet.com/sheets/abc?rowId=9001",
                )
            ])

    monkeypatch.setitem(CONNECTOR_FACTORIES, "smartsheet_signal", FakeSmartsheet)

    sources = client.get(f"/orgs/{org_id}/sources")
    assert sources.status_code == 200
    assert f"/orgs/{org_id}/sources/smartsheet/connect" in sources.text

    response = client.post(
        f"/orgs/{org_id}/sources/smartsheet/connect",
        data={"sheet_id": "123", "region": "us", "access_token": "secret-read-token"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(f"/orgs/{org_id}/sources?message=")
    assert response.headers["location"].endswith("#organize-signals")
    handoff = client.get(response.headers["location"])
    assert handoff.status_code == 200
    assert "Connected Smartsheet and read 1 new signal." in handoff.text
    assert 'id="organize-signals"' in handoff.text

    connector = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'smartsheet_signal'",
        (org_id,),
    ).fetchone()
    assert connector is not None
    assert connector["config"]["owner_user_id"] == test_user["id"]
    assert connector["project_id"] is None
    assert "secret-read-token" not in str(connector["credentials"])

    evidence = pg_conn.execute(
        "SELECT * FROM inbox_messages WHERE org_id = %s AND source = 'smartsheet_signal'",
        (org_id,),
    ).fetchone()
    assert evidence is not None
    assert evidence["is_personal"] is True
    assert str(evidence["owner_user_id"]) == test_user["id"]
    assert evidence["source_url"] == "https://app.smartsheet.com/sheets/abc?rowId=9001"
    assert "SSO cutover" in evidence["body"]

    connected = client.get(f"/orgs/{org_id}/sources")
    assert connected.status_code == 200
    assert "Smartsheet" in connected.text
    assert f"/orgs/{org_id}/sources/smartsheet/connect" not in connected.text


def test_smartsheet_source_tracer_rolls_back_failed_first_read(
    client, pg_conn, org_id, monkeypatch,
):
    from pmo_agents.connectors.errors import ConnectorError
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES

    class BrokenSmartsheet:
        def __init__(self, config, credentials):
            pass

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            raise ConnectorError("provider details must not leak")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "smartsheet_signal", BrokenSmartsheet)

    response = client.post(
        f"/orgs/{org_id}/sources/smartsheet/connect",
        data={"sheet_id": "123", "region": "us", "access_token": "wrong-secret"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(
        f"/orgs/{org_id}/sources/smartsheet/connect?error="
    )
    assert "provider%20details" not in response.headers["location"]
    assert pg_conn.execute(
        "SELECT 1 FROM org_connectors WHERE org_id = %s AND connector_type = 'smartsheet_signal'",
        (org_id,),
    ).fetchone() is None
    assert pg_conn.execute(
        "SELECT 1 FROM inbox_messages WHERE org_id = %s AND source = 'smartsheet_signal'",
        (org_id,),
    ).fetchone() is None



def test_smartsheet_personal_source_sync_and_disconnect_lifecycle(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    from datetime import datetime, timezone
    from pmo_agents.connectors.base import ExternalComm, SignalBatch
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES

    calls = {"count": 0}

    class FakeSmartsheet:
        def __init__(self, config, credentials):
            pass

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            calls["count"] += 1
            n = calls["count"]
            return SignalBatch([
                ExternalComm(
                    f"row-{n}@2026-10-01T0{n}:00:00Z",
                    "owner@example.com",
                    f"Smartsheet evidence {n}",
                    datetime(2026, 10, 1, n, tzinfo=timezone.utc),
                    source_url=f"https://app.smartsheet.com/sheets/abc?rowId={n}",
                )
            ])

    monkeypatch.setitem(CONNECTOR_FACTORIES, "smartsheet_signal", FakeSmartsheet)

    connected = client.post(
        f"/orgs/{org_id}/sources/smartsheet/connect",
        data={"sheet_id": "123", "region": "us", "access_token": "secret"},
        follow_redirects=False,
    )
    assert connected.status_code == 303
    connector_id = str(pg_conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND connector_type = 'smartsheet_signal'",
        (org_id,),
    ).fetchone()["id"])

    sources = client.get(f"/orgs/{org_id}/sources")
    assert f"/orgs/{org_id}/sources/connectors/{connector_id}/sync" in sources.text
    assert f"/orgs/{org_id}/sources/connectors/{connector_id}/disconnect-personal" in sources.text

    synced = client.post(
        f"/orgs/{org_id}/sources/connectors/{connector_id}/sync",
        follow_redirects=False,
    )
    assert synced.status_code == 303
    assert synced.headers["location"].startswith(f"/orgs/{org_id}/sources?message=")
    assert synced.headers["location"].endswith("#organize-signals")
    handoff = client.get(synced.headers["location"])
    assert "Read 1 new source signal." in handoff.text
    assert 'id="organize-signals"' in handoff.text
    rows = pg_conn.execute(
        "SELECT body, source_url FROM inbox_messages "
        "WHERE org_id = %s AND source = 'smartsheet_signal' ORDER BY occurred_at",
        (org_id,),
    ).fetchall()
    assert [row["body"] for row in rows] == ["Smartsheet evidence 1", "Smartsheet evidence 2"]
    assert rows[-1]["source_url"].endswith("rowId=2")

    disconnected = client.post(
        f"/orgs/{org_id}/sources/connectors/{connector_id}/disconnect-personal",
        follow_redirects=False,
    )
    assert disconnected.status_code == 303
    assert disconnected.headers["location"] == f"/orgs/{org_id}/sources"
    assert pg_conn.execute(
        "SELECT 1 FROM org_connectors WHERE id = %s", (connector_id,)
    ).fetchone() is None
    preserved = pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s AND source = 'smartsheet_signal'",
        (org_id,),
    ).fetchone()["n"]
    assert preserved == 2



def test_salesforce_source_tracer_connects_reads_and_preserves_lightning_link(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    from datetime import datetime, timezone
    from pmo_agents.connectors.base import ExternalComm, SignalBatch
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES

    class FakeSalesforce:
        def __init__(self, config, credentials):
            assert config["instance_url"] == "https://acme.my.salesforce.com"
            assert config["api_version"] == "v60.0"
            assert credentials["access_token"] == "salesforce-read-token"

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            return SignalBatch([
                ExternalComm(
                    "006000000000001AAA@2026-10-01T02:00:00Z",
                    None,
                    "Opportunity: Acme Renewal\nStage: Negotiation\nOpportunity close date: 2026-10-20",
                    datetime(2026, 10, 1, 2, tzinfo=timezone.utc),
                    source_url=(
                        "https://acme.my.salesforce.com/lightning/r/Opportunity/"
                        "006000000000001AAA/view"
                    ),
                )
            ])

    monkeypatch.setitem(CONNECTOR_FACTORIES, "salesforce_signal", FakeSalesforce)

    sources = client.get(f"/orgs/{org_id}/sources")
    assert sources.status_code == 200
    assert f"/orgs/{org_id}/sources/salesforce/oauth" in sources.text

    response = client.post(
        f"/orgs/{org_id}/sources/salesforce/connect",
        data={
            "instance_url": "https://acme.my.salesforce.com",
            "api_version": "v60.0",
            "access_token": "salesforce-read-token",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(f"/orgs/{org_id}/sources?message=")
    assert response.headers["location"].endswith("#organize-signals")

    handoff = client.get(response.headers["location"])
    assert handoff.status_code == 200
    assert "Connected Salesforce and read 1 new Opportunity signal." in handoff.text
    assert 'id="organize-signals"' in handoff.text
    assert f"/orgs/{org_id}/sources/salesforce/oauth" not in handoff.text

    connector = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'salesforce_signal'",
        (org_id,),
    ).fetchone()
    assert connector is not None
    assert connector["config"]["owner_user_id"] == test_user["id"]
    assert connector["project_id"] is None
    assert "salesforce-read-token" not in str(connector["credentials"])

    evidence = pg_conn.execute(
        "SELECT * FROM inbox_messages WHERE org_id = %s AND source = 'salesforce_signal'",
        (org_id,),
    ).fetchone()
    assert evidence is not None
    assert evidence["is_personal"] is True
    assert str(evidence["owner_user_id"]) == test_user["id"]
    assert evidence["source_url"].endswith(
        "/lightning/r/Opportunity/006000000000001AAA/view"
    )
    assert "Acme Renewal" in evidence["body"]


def test_salesforce_source_tracer_rolls_back_failed_first_read(
    client, pg_conn, org_id, monkeypatch,
):
    from pmo_agents.connectors.errors import ConnectorError
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES

    class BrokenSalesforce:
        def __init__(self, config, credentials):
            pass

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            raise ConnectorError("provider secret detail")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "salesforce_signal", BrokenSalesforce)

    response = client.post(
        f"/orgs/{org_id}/sources/salesforce/connect",
        data={
            "instance_url": "https://acme.my.salesforce.com",
            "api_version": "v60.0",
            "access_token": "wrong-secret",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(
        f"/orgs/{org_id}/sources/salesforce/connect?error="
    )
    assert "provider%20secret" not in response.headers["location"]
    assert pg_conn.execute(
        "SELECT 1 FROM org_connectors WHERE org_id = %s AND connector_type = 'salesforce_signal'",
        (org_id,),
    ).fetchone() is None


def test_smartsheet_connect_then_organize_surfaces_reviewable_work_on_today(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    from datetime import datetime, timezone

    from pmo_agents.connectors.base import ExternalComm, SignalBatch
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
    from pmo_agents.entitlements import grant_entitlement
    from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
    from webapp.deps import get_llm_client
    from webapp.main import app

    class FakeSmartsheet:
        def __init__(self, config, credentials):
            assert config["sheet_id"] == "123"
            assert credentials["access_token"] == "secret-read-token"

        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            return SignalBatch([
                ExternalComm(
                    "9001@2026-10-01T02:00:00Z",
                    "laura@example.com",
                    "Smartsheet: Customer Launch Plan\nTask: SSO cutover\nStatus: At Risk",
                    datetime(2026, 10, 1, 2, tzinfo=timezone.utc),
                    source_url="https://app.smartsheet.com/sheets/abc?rowId=9001",
                )
            ])

    grant_entitlement(pg_conn, org_id, "project_signals")
    monkeypatch.setitem(CONNECTOR_FACTORIES, "smartsheet_signal", FakeSmartsheet)
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient([
        tool_call_result([
            ("c1", "flag_project_signal", {
                "suggested_name": "Customer Launch",
                "rationale": "The Smartsheet row describes coordinated launch work with an at-risk SSO cutover.",
            }),
        ]),
    ])

    connected = client.post(
        f"/orgs/{org_id}/sources/smartsheet/connect",
        data={"sheet_id": "123", "region": "us", "access_token": "secret-read-token"},
        follow_redirects=False,
    )
    assert connected.status_code == 303
    assert connected.headers["location"].endswith("#organize-signals")

    organized = client.post(
        f"/orgs/{org_id}/discovery/run",
        follow_redirects=False,
    )
    assert organized.status_code == 303
    assert organized.headers["location"] == f"/orgs/{org_id}/today?discovery=1"

    today = client.get(organized.headers["location"])
    assert today.status_code == 200
    assert "Ondatrace found work to organize" in today.text
    assert "Customer Launch" in today.text
    assert "Build draft from evidence" in today.text
    assert "https://app.smartsheet.com/sheets/abc?rowId=9001" in today.text
    assert "Open source" in today.text

    candidate = pg_conn.execute(
        "SELECT id FROM discovered_work WHERE org_id = %s AND status = 'proposed'",
        (org_id,),
    ).fetchone()
    assert candidate is not None
    started = client.post(
        f"/orgs/{org_id}/discovery/{candidate['id']}/start",
        follow_redirects=False,
    )
    assert started.status_code == 303
    assert "?discovered=1" in started.headers["location"]
    project_id = started.headers["location"].split("/projects/", 1)[1].split("?", 1)[0]
    project = pg_conn.execute(
        "SELECT project_name, status FROM projects WHERE id = %s AND org_id = %s",
        (project_id, org_id),
    ).fetchone()
    assert project["project_name"] == "Customer Launch"
    assert project["status"] == "draft"
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM project_evidence_links WHERE project_id = %s",
        (project_id,),
    ).fetchone()["n"] == 1

    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient([
        tool_call_result([
            ("c2", "flag_risk", {
                "description": "SSO cutover is at risk.",
                "severity": "high",
                "excerpt": "Status: At Risk",
            }),
        ]),
        text_result("Done."),
    ])
    confirmed = client.post(
        f"/orgs/{org_id}/projects/{project_id}/confirm-discovery",
        data={
            "project_name": "Customer Launch",
            "sponsor": "",
            "target_completion_date": "",
            "problem_statement": "",
        },
        follow_redirects=False,
    )
    assert confirmed.status_code == 303
    assert confirmed.headers["location"].endswith("?confirmed=1&proposals=1")
    proposal = pg_conn.execute(
        """SELECT * FROM state_change_proposals
           WHERE project_id = %s AND target_type = 'risk' AND status = 'open'""",
        (project_id,),
    ).fetchone()
    assert proposal is not None
    assert proposal["proposed_value"]["description"] == "SSO cutover is at risk."
    source_message = pg_conn.execute(
        "SELECT id FROM inbox_messages WHERE org_id = %s AND source = 'smartsheet_signal'",
        (org_id,),
    ).fetchone()
    assert str(proposal["inbox_message_id"]) == str(source_message["id"])

    # A per-source suggestion is reviewed on its project's page; portfolio reasoning decides Today.
    final_today = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert final_today.status_code == 200
    assert "New risk (high): SSO cutover is at risk." in final_today.text
    assert "Status: At Risk" in final_today.text
    assert "laura@example.com (smartsheet signal)" in final_today.text.lower()


def test_unfinished_slack_connection_links_through_management_to_channel_picker(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    connector_id = create_org_connector(
        pg_conn, org_id, None, "slack_signal", "signal",
        credentials={"team_name": "Acme Corp", "bot_token": "xoxb-fake"}, enabled=False,
    )
    resp = client.get(f"/orgs/{org_id}/sources")
    assert "Setup incomplete" in resp.text
    assert f'href="/orgs/{org_id}/sources/slack">Manage channels</a>' in resp.text
    detail = client.get(f"/orgs/{org_id}/sources/slack")
    assert f'href="/orgs/{org_id}/connectors/{connector_id}/slack/choose-channel">Choose channels</a>' in detail.text

