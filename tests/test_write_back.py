"""Writing approved changes back to a customer's tool: off by default, the approver's own connection,
checked before writing, reversible, and recorded."""
from datetime import datetime, timezone

import pytest

from pmo_agents import write_back
from pmo_agents.action_policy import ActionDisposition, ActionKind, decide_action
from pmo_agents.connectors.base import ExternalComm
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
from pmo_agents.connectors.tools import create_org_connector, insert_inbox_message_from_external
from pmo_agents.write_back import WriteBackError


class FakeTool:
    """A tool holding one milestone, shared by every connection (like a real Kantata account)."""
    tool = "kantata"
    writable_fields = {"story": frozenset({"due_date"})}
    records = {}
    notes = []
    fail_write = False
    fail_note = False
    seen_tokens = []

    def __init__(self, config, credentials):
        FakeTool.seen_tokens.append(credentials.get("access_token"))

    def parse_record(self, external_id):
        kind, _, rest = external_id.partition(":")
        return ("story", rest.split("@")[0]) if kind == "stories" else None

    def read_field(self, kind, record_id, field):
        return FakeTool.records[(kind, record_id)][field]

    def write_field(self, kind, record_id, field, value):
        if FakeTool.fail_write:
            raise ConnectorError("Kantata refused the change.")
        FakeTool.records[(kind, record_id)][field] = value

    def add_note(self, kind, record_id, text):
        if FakeTool.fail_note:
            raise ConnectorError("Kantata refused the note.")
        FakeTool.notes.append((record_id, text))


@pytest.fixture(autouse=True)
def fake_tool(monkeypatch):
    FakeTool.records = {("story", "1"): {"due_date": "2026-11-01"}}
    FakeTool.notes, FakeTool.seen_tokens = [], []
    FakeTool.fail_write = FakeTool.fail_note = False
    monkeypatch.setitem(write_back.WRITE_TARGETS, "kantata_signal", FakeTool)
    return FakeTool


@pytest.fixture
def colleague_id(pg_conn, org_id):
    user_id = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('colleague@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    return user_id


def _connection(pg_conn, org_id, user_id, token="my-token"):
    assert "kantata_signal" in PERSONAL_SIGNAL_TYPES
    return create_org_connector(pg_conn, org_id, None, "kantata_signal", "signal",
                                config={"owner_user_id": user_id, "workspace_ids": []},
                                credentials={"access_token": token})


def _request(pg_conn, org_id, connector_id, approver, **kw):
    args = dict(connector_id=connector_id, record_kind="story", record_id="1", field="due_date",
                expected_old="2026-11-01", new_value="2026-11-15", approved_by=approver,
                note="Go-live moved from ~~Nov 1~~ to Nov 15, approved in Ondatrace.")
    args.update(kw)
    return write_back.request_change(pg_conn, org_id, **args)


def test_external_record_changes_are_always_review_only():
    assert decide_action(ActionKind.EXTERNAL_RECORD_CHANGE).disposition == ActionDisposition.REQUIRE_REVIEW


def test_nothing_is_written_until_the_org_switches_the_tool_on(pg_conn, org_id, member_id):
    cid = _connection(pg_conn, org_id, member_id)
    with pytest.raises(WriteBackError, match="switched off"):
        _request(pg_conn, org_id, cid, member_id)
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    change_id = _request(pg_conn, org_id, cid, member_id)
    write_back.set_write_back(pg_conn, org_id, "kantata", False)
    with pytest.raises(WriteBackError, match="switched off"):
        write_back.apply_change(pg_conn, org_id, change_id)
    assert FakeTool.records[("story", "1")]["due_date"] == "2026-11-01"


def test_an_approved_change_is_written_with_a_visible_note_and_recorded(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    cid = _connection(pg_conn, org_id, member_id)
    change = write_back.apply_change(pg_conn, org_id, _request(pg_conn, org_id, cid, member_id))

    assert change["status"] == "applied" and change["applied_at"] and change["error"] is None
    assert FakeTool.records[("story", "1")]["due_date"] == "2026-11-15"
    assert FakeTool.notes == [("1", "Go-live moved from ~~Nov 1~~ to Nov 15, approved in Ondatrace.")]
    assert FakeTool.seen_tokens[-1] == "my-token"
    [logged] = write_back.history(pg_conn, org_id, "kantata", "story", "1")
    assert (logged["old_value"], logged["new_value"]) == ("2026-11-01", "2026-11-15")
    assert logged["approved_by_email"] == "member@example.com"
    # Applying again does nothing more.
    assert write_back.apply_change(pg_conn, org_id, change["id"])["attempts"] == 1


def test_a_record_edited_since_approval_is_not_overwritten(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    change_id = _request(pg_conn, org_id, _connection(pg_conn, org_id, member_id), member_id)
    FakeTool.records[("story", "1")]["due_date"] = "2026-11-08"  # someone edited it in Kantata

    change = write_back.apply_change(pg_conn, org_id, change_id)

    assert change["status"] == "stale" and "nothing was written" in change["error"]
    assert FakeTool.records[("story", "1")]["due_date"] == "2026-11-08" and not FakeTool.notes
    with pytest.raises(WriteBackError):
        write_back.apply_change(pg_conn, org_id, change_id)


def test_changes_are_written_only_with_the_approvers_own_connection(pg_conn, org_id, member_id, colleague_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    someone_elses = _connection(pg_conn, org_id, colleague_id, token="colleague-token")
    with pytest.raises(WriteBackError, match="your own connection"):
        _request(pg_conn, org_id, someone_elses, member_id)
    # Nor can someone else undo a change written with the member's connection.
    mine = _connection(pg_conn, org_id, member_id)
    change = write_back.apply_change(pg_conn, org_id, _request(pg_conn, org_id, mine, member_id))
    with pytest.raises(WriteBackError, match="your own connection"):
        write_back.revert_change(pg_conn, org_id, change["id"], colleague_id)
    assert FakeTool.records[("story", "1")]["due_date"] == "2026-11-15"


def test_only_fields_the_tool_allows_can_change(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    cid = _connection(pg_conn, org_id, member_id)
    with pytest.raises(WriteBackError, match="can't change"):
        _request(pg_conn, org_id, cid, member_id, field="budget")
    with pytest.raises(WriteBackError, match="already the current value"):
        _request(pg_conn, org_id, cid, member_id, new_value="2026-11-01")


def test_a_failed_write_can_be_retried_a_few_times(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    change_id = _request(pg_conn, org_id, _connection(pg_conn, org_id, member_id), member_id)
    FakeTool.fail_write = True
    failed = write_back.apply_change(pg_conn, org_id, change_id)
    assert failed["status"] == "failed" and failed["error"] == "Kantata refused the change."
    FakeTool.fail_write = False
    assert write_back.apply_change(pg_conn, org_id, change_id)["status"] == "applied"


def test_a_change_that_landed_without_its_note_says_so(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    FakeTool.fail_note = True
    change = write_back.apply_change(
        pg_conn, org_id, _request(pg_conn, org_id, _connection(pg_conn, org_id, member_id), member_id))
    assert change["status"] == "applied" and "note wasn't added" in change["error"]


def test_undo_restores_the_old_value_unless_someone_edited_since(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    cid = _connection(pg_conn, org_id, member_id)
    first = write_back.apply_change(pg_conn, org_id, _request(pg_conn, org_id, cid, member_id))
    reverted = write_back.revert_change(pg_conn, org_id, first["id"], member_id)
    assert reverted["status"] == "reverted" and FakeTool.records[("story", "1")]["due_date"] == "2026-11-01"

    second = write_back.apply_change(pg_conn, org_id, _request(pg_conn, org_id, cid, member_id))
    FakeTool.records[("story", "1")]["due_date"] = "2026-12-01"  # edited in Kantata afterwards
    with pytest.raises(WriteBackError, match="changed this record after"):
        write_back.revert_change(pg_conn, org_id, second["id"], member_id)
    assert FakeTool.records[("story", "1")]["due_date"] == "2026-12-01"


def test_one_approved_proposal_changes_a_field_once(pg_conn, org_id, member_id):
    write_back.set_write_back(pg_conn, org_id, "kantata", True)
    cid = _connection(pg_conn, org_id, member_id)
    proposal_id = str(pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, target_type, field_name, proposed_value, rationale) "
        "VALUES (%s, 'task', 'due_date', '\"2026-11-15\"', 'test') RETURNING id", (org_id,),
    ).fetchone()["id"])
    _request(pg_conn, org_id, cid, member_id, proposal_id=proposal_id)
    with pytest.raises(WriteBackError, match="already sent"):
        _request(pg_conn, org_id, cid, member_id, proposal_id=proposal_id)


def test_evidence_points_back_to_its_record(pg_conn, org_id, member_id):
    cid = _connection(pg_conn, org_id, member_id)
    mid = insert_inbox_message_from_external(
        pg_conn, org_id, cid, "kantata_signal",
        ExternalComm("stories:1@2026-10-01T11:00:00Z", None, "Kantata milestone", datetime.now(timezone.utc)),
        owner_user_id=member_id)
    record = write_back.record_for_evidence(pg_conn, org_id, mid)
    assert (record.connector_id, record.kind, record.record_id) == (cid, "story", "1")
    post = insert_inbox_message_from_external(
        pg_conn, org_id, cid, "kantata_signal",
        ExternalComm("posts:5@2026-10-01T11:00:00Z", None, "A post", datetime.now(timezone.utc)),
        owner_user_id=member_id)
    assert write_back.record_for_evidence(pg_conn, org_id, post) is None


def test_set_write_back_cli(pg_conn, org_id, monkeypatch, capsys):
    import sys
    from contextlib import contextmanager

    import webapp.cli as cli

    @contextmanager
    def _conn():
        yield pg_conn

    monkeypatch.setattr(cli, "get_conn", _conn)
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    monkeypatch.setattr(sys, "argv", ["cli", "set-write-back", "--org-id", org_id, "--tool", "Kantata", "--enable"])
    cli.main()
    assert write_back.write_back_enabled(pg_conn, org_id, "kantata")
    assert '"write_back_enabled": true' in capsys.readouterr().out
