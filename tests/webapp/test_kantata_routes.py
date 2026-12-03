from datetime import datetime, timezone

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES


class _Kantata:
    seen_config = None

    def __init__(self, config, credentials):
        _Kantata.seen_config = config

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        return SignalBatch([ExternalComm("stories:1@2026-10-01T11:00:00Z", None,
                                         "Kantata milestone: Go-live\nProject: Acme rollout",
                                         datetime(2026, 10, 1, tzinfo=timezone.utc),
                                         source_url="https://app.mavenlink.com/workspaces/10")])


def test_connecting_kantata_reads_it_and_keeps_the_token_encrypted(client, pg_conn, org_id, test_user, monkeypatch):
    monkeypatch.setitem(CONNECTOR_FACTORIES, "kantata_signal", _Kantata)
    page = client.get(f"/orgs/{org_id}/sources")
    assert f"/orgs/{org_id}/sources/kantata/connect" in page.text
    assert client.get(f"/orgs/{org_id}/sources/kantata/connect").status_code == 200

    response = client.post(
        f"/orgs/{org_id}/sources/kantata/connect",
        data={"access_token": "secret-kantata-token", "workspace_ids": "10, 20"}, follow_redirects=False,
    )

    assert response.status_code == 303 and response.headers["location"].endswith("#organize-signals")
    assert "Connected Kantata and read 1 new signal." in client.get(response.headers["location"]).text
    connector = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'kantata_signal'", (org_id,),
    ).fetchone()
    assert connector["config"] == {"owner_user_id": test_user["id"], "workspace_ids": [10, 20]}
    assert "secret-kantata-token" not in str(connector["credentials"])
    evidence = pg_conn.execute(
        "SELECT * FROM inbox_messages WHERE org_id = %s AND source = 'kantata_signal'", (org_id,),
    ).fetchone()
    assert evidence["owner_user_id"] is not None and evidence["is_personal"]
    assert evidence["source_url"] == "https://app.mavenlink.com/workspaces/10"
    connected = client.get(f"/orgs/{org_id}/sources").text
    assert "Kantata" in connected and f"/orgs/{org_id}/sources/kantata/connect" not in connected


def test_a_failed_first_read_keeps_nothing_and_leaks_nothing(client, pg_conn, org_id, monkeypatch):
    class Broken(_Kantata):
        def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
            raise ConnectorError("provider details must not leak")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "kantata_signal", Broken)
    response = client.post(f"/orgs/{org_id}/sources/kantata/connect",
                           data={"access_token": "wrong"}, follow_redirects=False)
    assert response.status_code == 303 and "error=" in response.headers["location"]
    assert "provider" not in response.headers["location"]
    assert not pg_conn.execute(
        "SELECT 1 FROM org_connectors WHERE org_id = %s AND connector_type = 'kantata_signal'", (org_id,),
    ).fetchone()


def test_bad_project_ids_are_explained_before_anything_is_read(client, pg_conn, org_id, monkeypatch):
    class MustNotRead(_Kantata):
        def pull_comms_batch(self, *args, **kwargs):
            raise AssertionError("must not read")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "kantata_signal", MustNotRead)
    response = client.post(f"/orgs/{org_id}/sources/kantata/connect",
                           data={"access_token": "t", "workspace_ids": "10, acme"}, follow_redirects=False)
    assert "error=" in response.headers["location"]
    assert "numbers" in client.get(response.headers["location"]).text
