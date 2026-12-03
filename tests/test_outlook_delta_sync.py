from datetime import datetime, timezone
import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.email_sync.errors import ExpiredEmailCursor
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.email_sync import tools
from pmo_agents.encryption import decrypt_text
from pmo_agents.source_access import can_read_messages

_REAL_HTTPX_CLIENT = httpx.Client
GRAPH = "https://graph.microsoft.com"
INBOX = "/v1.0/me/mailFolders/inbox/messages/delta"
SENT = "/v1.0/me/mailFolders/sentitems/messages/delta"
CANON_INBOX = "/v1.0/me/mailfolders('INBOX-ID')/messages/delta"
CANON_SENT = "/v1.0/me/mailfolders('SENT-ID')/messages/delta"


def _client_factory(handler):
    class Factory:
        def __init__(self, *args, **kwargs):
            self._client = _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(handler), timeout=30.0)

        def __enter__(self):
            return self._client

        def __exit__(self, *args):
            self._client.close()
    return Factory


def _message(mid, *, received="2026-09-01T12:00:00Z", sent=None):
    row = {
        "id": mid,
        "subject": f"Subject {mid}",
        "sender": {"emailAddress": {"address": "pm@example.com"}},
        "body": {"contentType": "text", "content": f"Body {mid}"},
        "webLink": f"https://outlook.office.com/mail/deeplink/read/{mid}",
    }
    if received is not None:
        row["receivedDateTime"] = received
    if sent is not None:
        row["sentDateTime"] = sent
    return row


def _cursor(path, token):
    return {"url": f"{GRAPH}{path}?$deltatoken={token}", "path": path}


def test_initial_scan_is_bounded_across_inbox_and_sent_and_binds_canonical_paths(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            assert request.url.path == INBOX
            assert request.url.params.get("changeType") == "created"
            assert "sentDateTime" in request.url.params["$select"]
            return httpx.Response(200, json={
                "value": [_message("in-1")],
                "@odata.nextLink": f"{GRAPH}{CANON_INBOX}?$skiptoken=inbox-page-2",
            })
        if len(calls) == 2:
            assert request.url.path == CANON_INBOX
            assert request.url.params.get("$skiptoken") == "inbox-page-2"
            assert "changeType" not in request.url.params
            return httpx.Response(200, json={
                "value": [_message("in-2"), {"id": "gone", "@removed": {"reason": "deleted"}}],
                "@odata.deltaLink": f"{GRAPH}{CANON_INBOX}?$deltatoken=inbox-done",
            })
        assert request.url.path == SENT
        assert request.url.params.get("changeType") == "created"
        return httpx.Response(200, json={
            "value": [_message("sent-1", received=None, sent="2026-10-01T13:14:15Z")],
            "@odata.deltaLink": f"{GRAPH}{CANON_SENT}?$deltatoken=sent-done",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )

    first = OutlookClient().list_changes_batch(
        "token", datetime(2026, 9, 30, tzinfo=timezone.utc), max_pages=2,
    )
    assert [m.external_id for m in first.messages] == ["in-1", "in-2"]
    assert first.completed_state is None
    assert first.checkpoint["kind"] == "folder_delta"
    assert first.checkpoint["folder"] == "sentitems"
    assert first.checkpoint["initial"] is True
    assert first.checkpoint["completed"]["inbox"]["path"] == CANON_INBOX

    done = OutlookClient().list_changes_batch(
        "token", None, checkpoint=first.checkpoint, max_pages=1,
    )
    assert [m.external_id for m in done.messages] == ["sent-1"]
    assert done.checkpoint is None
    assert done.messages[0].occurred_at == datetime(2026, 10, 1, 13, 14, 15, tzinfo=timezone.utc)
    assert done.messages[0].source_url.endswith("/sent-1")
    assert set(done.completed_state["folders"]) == {"inbox", "sentitems"}
    assert done.completed_state["folders"]["inbox"]["path"] == CANON_INBOX
    assert done.completed_state["folders"]["sentitems"]["path"] == CANON_SENT


def test_completed_two_folder_state_reads_incremental_changes_from_each_folder(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == CANON_INBOX:
            assert request.url.params.get("$deltatoken") == "in-old"
            return httpx.Response(200, json={
                # Old received date is still eligible because delta membership, not date filtering,
                # establishes that Graph newly exposed it to Inbox.
                "value": [_message("late-in", received="2026-01-15T12:00:00Z")],
                "@odata.deltaLink": f"{GRAPH}{CANON_INBOX}?$deltatoken=in-new",
            })
        assert request.url.path == CANON_SENT
        assert request.url.params.get("$deltatoken") == "sent-old"
        return httpx.Response(200, json={
            "value": [_message("new-sent", received=None, sent="2026-10-01T15:00:00Z")],
            "@odata.deltaLink": f"{GRAPH}{CANON_SENT}?$deltatoken=sent-new",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    batch = OutlookClient().list_changes_batch(
        "token",
        datetime(2026, 10, 1, tzinfo=timezone.utc),
        completed_state={
            "folders": {
                "inbox": _cursor(CANON_INBOX, "in-old"),
                "sentitems": _cursor(CANON_SENT, "sent-old"),
            }
        },
        max_pages=2,
    )

    assert [m.external_id for m in batch.messages] == ["late-in", "new-sent"]
    assert batch.messages[0].occurred_at.year == 2026
    assert batch.completed_state["folders"]["inbox"]["url"].endswith("$deltatoken=in-new")
    assert batch.completed_state["folders"]["sentitems"]["url"].endswith("$deltatoken=sent-new")
    assert len(calls) == 2


def test_legacy_inbox_completed_cursor_bootstraps_sent_without_replaying_inbox(monkeypatch):
    calls = []
    legacy = f"{GRAPH}{INBOX}?$deltatoken=legacy-inbox"

    def handler(request):
        calls.append(request)
        assert request.url.path == SENT
        return httpx.Response(200, json={
            "value": [_message("sent", received=None, sent="2026-10-01T16:00:00Z")],
            "@odata.deltaLink": f"{GRAPH}{CANON_SENT}?$deltatoken=sent-baseline",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    batch = OutlookClient().list_changes_batch(
        "token", None, completed_state={"delta_url": legacy}, max_pages=1,
    )

    assert len(calls) == 1
    assert [m.external_id for m in batch.messages] == ["sent"]
    assert batch.completed_state["folders"]["inbox"] == {"url": legacy, "path": INBOX}
    assert batch.completed_state["folders"]["sentitems"]["path"] == CANON_SENT


def test_legacy_inbox_checkpoint_finishes_then_bootstraps_sent(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            assert request.url.path == INBOX
            assert request.url.params.get("$skiptoken") == "page-2"
            return httpx.Response(200, json={
                "value": [_message("in-2")],
                "@odata.deltaLink": f"{GRAPH}{INBOX}?$deltatoken=in-done",
            })
        assert request.url.path == SENT
        return httpx.Response(200, json={
            "value": [],
            "@odata.deltaLink": f"{GRAPH}{SENT}?$deltatoken=sent-done",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    batch = OutlookClient().list_changes_batch(
        "token",
        None,
        checkpoint={
            "kind": "delta",
            "url": f"{GRAPH}{INBOX}?$skiptoken=page-2",
            "initial": False,
            "seen": [],
        },
        max_pages=2,
    )
    assert [m.external_id for m in batch.messages] == ["in-2"]
    assert set(batch.completed_state["folders"]) == {"inbox", "sentitems"}


@pytest.mark.parametrize("status,payload", [
    (410, {"error": {"code": "Gone"}}),
    (400, {"error": {"code": "syncStateNotFound"}}),
    (404, {"error": {"code": "resyncRequired"}}),
])
def test_known_expired_cursor_in_either_folder_requests_full_replay(monkeypatch, status, payload):
    def handler(request):
        if request.url.path == CANON_INBOX:
            return httpx.Response(200, json={
                "value": [],
                "@odata.deltaLink": f"{GRAPH}{CANON_INBOX}?$deltatoken=in-new",
            })
        return httpx.Response(status, json=payload)

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    with pytest.raises(ExpiredEmailCursor):
        OutlookClient().list_changes_batch(
            "token",
            None,
            completed_state={
                "folders": {
                    "inbox": _cursor(CANON_INBOX, "in-old"),
                    "sentitems": _cursor(CANON_SENT, "sent-old"),
                }
            },
            max_pages=2,
        )


def test_arbitrary_graph_error_is_not_mislabeled_as_cursor_expiration(monkeypatch):
    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client",
        _client_factory(lambda request: httpx.Response(
            403, json={"error": {"code": "Authorization_RequestDenied"}}
        )),
    )
    with pytest.raises(ConnectorError, match="HTTP 403"):
        OutlookClient().list_changes_batch("token", None)


def test_foreign_or_path_mismatched_saved_cursor_is_rejected_before_credentials_follow_it(monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        raise AssertionError("unsafe cursor made an HTTP request")

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    with pytest.raises(ConnectorError, match="unsafe pagination link"):
        OutlookClient().list_changes_batch(
            "token",
            None,
            completed_state={
                "folders": {
                    "inbox": {"url": "https://evil.example/steal?$deltatoken=x", "path": CANON_INBOX},
                    "sentitems": _cursor(CANON_SENT, "sent"),
                }
            },
        )
    with pytest.raises(ConnectorError, match="unsafe pagination link"):
        OutlookClient().list_changes_batch(
            "token",
            None,
            completed_state={
                "folders": {
                    "inbox": {"url": f"{GRAPH}{CANON_SENT}?$deltatoken=x", "path": CANON_INBOX},
                    "sentitems": _cursor(CANON_SENT, "sent"),
                }
            },
        )
    assert called is False


def test_provider_cannot_switch_canonical_collection_path_mid_folder(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json={
                "value": [],
                "@odata.nextLink": f"{GRAPH}{CANON_INBOX}?$skiptoken=next",
            })
        return httpx.Response(200, json={
            "value": [],
            # Different collection path after it was bound by the first provider response.
            "@odata.deltaLink": f"{GRAPH}/v1.0/me/mailfolders('OTHER-ID')/messages/delta?$deltatoken=x",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    with pytest.raises(ConnectorError, match="unsafe pagination link"):
        OutlookClient().list_changes_batch("token", None, max_pages=2)
    assert len(calls) == 2


def test_completed_state_requires_both_folder_cursors_before_any_request(monkeypatch):
    called = False

    def handler(request):
        nonlocal called
        called = True
        raise AssertionError("incomplete saved state made a provider request")

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    with pytest.raises(ConnectorError, match="invalid completed delta state"):
        OutlookClient().list_changes_batch(
            "token",
            None,
            completed_state={"folders": {"inbox": _cursor(CANON_INBOX, "in")}},
        )
    assert called is False


def test_durable_email_sync_waits_for_sent_items_before_advancing_watermark(
    pg_conn, org_id, member_id, monkeypatch,
):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == INBOX:
            return httpx.Response(200, json={
                "value": [_message("in-0")],
                "@odata.nextLink": f"{GRAPH}{CANON_INBOX}?$skiptoken=1",
            })
        if request.url.path == CANON_INBOX:
            page = int(request.url.params["$skiptoken"])
            payload = {"value": [_message(f"in-{page}")]}
            if page < 4:
                payload["@odata.nextLink"] = f"{GRAPH}{CANON_INBOX}?$skiptoken={page + 1}"
            else:
                payload["@odata.deltaLink"] = f"{GRAPH}{CANON_INBOX}?$deltatoken=in-done"
            return httpx.Response(200, json=payload)
        assert request.url.path == SENT
        return httpx.Response(200, json={
            "value": [_message("sent-1", received=None, sent="2026-10-01T18:00:00Z")],
            "@odata.deltaLink": f"{GRAPH}{CANON_SENT}?$deltatoken=sent-done",
        })

    monkeypatch.setattr(
        "pmo_agents.email_sync.outlook_client.httpx.Client", _client_factory(handler)
    )
    connection_id = tools.create_connection(
        pg_conn,
        member_id,
        "microsoft",
        {"access_token": "token", "refresh_token": "refresh", "expires_in": 3600},
        "owner@example.com",
    )
    client = OutlookClient()

    first = tools.pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, client)
    assert first == {"pulled": 5, "skipped_duplicate": 0, "sync_complete": False}
    state = pg_conn.execute(
        "SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["last_synced_at"] is None
    assert state["completed_provider_state"] is None
    progress = json.loads(decrypt_text(state["checkpoint"]))
    assert progress["provider"]["folder"] == "sentitems"
    assert progress["provider"]["initial"] is True
    assert progress["provider"]["completed"]["inbox"]["path"] == CANON_INBOX

    done = tools.pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, client)
    assert done == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": True}
    state = pg_conn.execute(
        "SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["checkpoint"] is None and state["last_synced_at"] is not None
    completed = json.loads(decrypt_text(state["completed_provider_state"]))["provider"]
    assert set(completed["folders"]) == {"inbox", "sentitems"}

    rows = pg_conn.execute(
        "SELECT id, is_personal, owner_user_id FROM inbox_messages WHERE org_id = %s ORDER BY external_id",
        (org_id,),
    ).fetchall()
    assert len(rows) == 6
    assert all(row["is_personal"] and str(row["owner_user_id"]) == member_id for row in rows)
    ids = [str(row["id"]) for row in rows]
    assert can_read_messages(pg_conn, org_id, member_id, ids)
    assert not can_read_messages(pg_conn, org_id, "another-person", ids)
