import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from pmo_agents import assistant_triage as triage
from pmo_agents.config import settings
from pmo_agents.source_access import can_read_messages

NOW = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)


@pytest.fixture
def lead(pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=true WHERE org_id=%s AND user_id=%s", (org_id, member_id))
    return member_id


def message(conn, org, body="Testing moves to May 15.", **options):
    return str(conn.execute("""INSERT INTO inbox_messages
        (org_id,source,body,is_personal,owner_user_id,access_mode,source_state)
        VALUES (%s,'chat',%s,%s,%s,%s,%s) RETURNING id""",
        (org, body, options.get("personal", False), options.get("owner"),
         options.get("mode", "org"), options.get("state", "current"))).fetchone()["id"])


def other_member(conn, org):
    user = str(conn.execute("INSERT INTO users(email,password_hash) VALUES (%s,'x') RETURNING id",
                           (str(uuid4())+"@example.com",)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs(org_id,user_id,can_access_portfolio) VALUES (%s,%s,true)", (org, user))
    return user


def first(conn, org, user, **kwargs):
    return triage.claim(conn, org, user, str(uuid4()), now=NOW, **kwargs)["items"][0]


def submit(conn, org, user, item, **kwargs):
    return triage.submit(conn, org, user, item["lease_id"], kwargs.pop("request_id", str(uuid4())),
                         item["source_revision"], kwargs.pop("outcome", "no_supported_change"),
                         kwargs.pop("reason", "No supported field change in this message."), now=kwargs.pop("now", NOW), **kwargs)


@pytest.mark.parametrize("personal,owner_kind,mode,grant,state", [
    (False, None, "org", False, "current"),
    (True, "self", "org", False, "current"),
    (True, "other", "org", True, "current"),
    (True, None, "org", True, "current"),
    (False, None, "restricted", True, "current"),
    (False, None, "restricted", False, "current"),
    (False, None, "revoked", True, "current"),
    (False, None, "org", False, "deleted"),
    (False, None, "org", False, "superseded"),
])
def test_queue_counts_and_shared_source_access_agree(pg_conn, org_id, lead, personal, owner_kind, mode, grant, state):
    owner = lead if owner_kind == "self" else other_member(pg_conn, org_id) if owner_kind == "other" else None
    mid = message(pg_conn, org_id, personal=personal, owner=owner, mode=mode, state=state)
    if grant:
        pg_conn.execute("INSERT INTO source_access_grants(org_id,message_id,user_id) VALUES (%s,%s,%s)", (org_id, mid, lead))
    expected = can_read_messages(pg_conn, org_id, lead, [mid])
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == int(expected)
    batch = triage.claim(pg_conn, org_id, lead, str(uuid4()), now=NOW)
    assert [i["message_id"] for i in batch["items"]] == ([mid] if expected else [])


def test_claim_is_stable_and_unsubmitted_read_stays_pending(pg_conn, org_id, lead):
    message(pg_conn, org_id)
    req = str(uuid4())
    a = triage.claim(pg_conn, org_id, lead, req, 1, now=NOW)
    b = triage.claim(pg_conn, org_id, lead, req, 1, now=NOW)
    assert a == b
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 1
    assert triage.status(pg_conn, org_id, lead, now=NOW)["leased"] == 1
    with pytest.raises(ValueError, match="same batch limit"):
        triage.claim(pg_conn, org_id, lead, req, 2, now=NOW)


def test_overlap_expiry_and_reclaim_preserve_work(pg_conn, org_id, lead):
    message(pg_conn, org_id)
    second = other_member(pg_conn, org_id)
    old = first(pg_conn, org_id, lead)
    assert triage.claim(pg_conn, org_id, second, str(uuid4()), now=NOW)["items"] == []
    new = triage.claim(pg_conn, org_id, second, str(uuid4()), now=NOW + timedelta(minutes=16))["items"][0]
    assert new["message_id"] == old["message_id"] and new["lease_id"] != old["lease_id"]
    with pytest.raises(ValueError, match="unavailable"):
        submit(pg_conn, org_id, lead, old, now=NOW + timedelta(minutes=16))
    submit(pg_conn, org_id, second, new, now=NOW + timedelta(minutes=16))
    assert triage.status(pg_conn, org_id, lead, now=NOW + timedelta(minutes=16))["pending"] == 0


def proposal(conn, org):
    p = str(conn.execute("""INSERT INTO projects(org_id,project_name,status,target_completion_date)
        VALUES (%s,'Launch','finalized','2027-05-01') RETURNING id""", (org,)).fetchone()["id"])
    return {"project_id": p, "field": "target_completion_date", "current_value": "2027-05-01",
            "new_value": "2027-05-15", "reason": "Testing needs a later date.", "quote": "Testing moves to May 15."}


def test_proposals_are_atomic_evidence_linked_and_idempotent(pg_conn, org_id, lead):
    mid = message(pg_conn, org_id)
    item, p = first(pg_conn, org_id, lead), proposal(pg_conn, org_id)
    invalid = {**p, "quote": "Invented evidence"}
    req = str(uuid4())
    with pytest.raises(ValueError, match="quote"):
        submit(pg_conn, org_id, lead, item, request_id=req, outcome="proposals", proposals=[p, invalid])
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id=%s", (org_id,)).fetchone()["n"] == 0
    result = submit(pg_conn, org_id, lead, item, request_id=req, outcome="proposals", proposals=[p])
    assert result == submit(pg_conn, org_id, lead, item, request_id=req, outcome="proposals", proposals=[p], now=NOW + timedelta(days=1))
    with pytest.raises(ValueError, match="different submitted"):
        submit(pg_conn, org_id, lead, item)
    saved = pg_conn.execute("SELECT * FROM state_change_proposals WHERE id=%s", (result["proposal_ids"][0],)).fetchone()
    assert saved["status"] == "open" and str(saved["inbox_message_id"]) == mid
    assert saved["evidence_refs"][0]["excerpt"] == p["quote"]
    assert len(saved["evidence_refs"][0]["source_body_hash"]) == 64
    date = pg_conn.execute("SELECT target_completion_date::text AS value FROM projects WHERE id=%s", (p["project_id"],)).fetchone()["value"]
    assert date == "2027-05-01"
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 0


def test_source_edits_revocation_and_membership_changes_invalidate_claim(pg_conn, org_id, lead):
    mid = message(pg_conn, org_id)
    item = first(pg_conn, org_id, lead)
    pg_conn.execute("UPDATE inbox_messages SET body='Testing now moves to May 18.' WHERE id=%s", (mid,))
    with pytest.raises(ValueError, match="source changed"):
        submit(pg_conn, org_id, lead, item)
    new = first(pg_conn, org_id, lead)
    assert new["source_revision"] != item["source_revision"]
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 0
    with pytest.raises(ValueError, match="unavailable"):
        submit(pg_conn, org_id, lead, new)
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, lead))
    with pytest.raises(PermissionError):
        triage.claim(pg_conn, org_id, lead, str(uuid4()), now=NOW)


def test_target_change_and_wrong_project_do_not_complete_source(pg_conn, org_id, lead):
    message(pg_conn, org_id)
    item, p = first(pg_conn, org_id, lead), proposal(pg_conn, org_id)
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-02' WHERE id=%s", (p["project_id"],))
    with pytest.raises(ValueError, match="target value changed"):
        submit(pg_conn, org_id, lead, item, outcome="proposals", proposals=[p])
    with pytest.raises(ValueError, match="project is unavailable"):
        submit(pg_conn, org_id, lead, item, outcome="proposals", proposals=[{**p, "project_id": str(uuid4())}])
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 1


def test_expired_lease_and_oversized_sources_are_pending(pg_conn, org_id, lead):
    message(pg_conn, org_id)
    message(pg_conn, org_id, body="x" * (triage.MAX_SOURCE + 1))
    item = first(pg_conn, org_id, lead)
    with pytest.raises(ValueError, match="expired"):
        submit(pg_conn, org_id, lead, item, now=NOW + timedelta(minutes=15))
    info = triage.status(pg_conn, org_id, lead, now=NOW + timedelta(minutes=15))
    assert info["pending"] == 2 and info["oversized"] == 1 and info["leased"] == 0


def test_no_supported_change_is_recorded_separately_from_inbox_classification(pg_conn, org_id, lead):
    mid = message(pg_conn, org_id)
    result = submit(pg_conn, org_id, lead, first(pg_conn, org_id, lead))
    assert result["proposal_ids"] == [] and result["outcome"] == "no_supported_change"
    row = pg_conn.execute("SELECT disposition_reason FROM assistant_triage_entries WHERE message_id=%s", (mid,)).fetchone()
    assert "No supported" in row["disposition_reason"]
    assert pg_conn.execute("SELECT status FROM inbox_messages WHERE id=%s", (mid,)).fetchone()["status"] == "new"


def test_unassigned_sources_require_portfolio_access_and_current_membership(pg_conn, org_id, lead):
    message(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET is_owner=false,can_access_portfolio=false WHERE org_id=%s AND user_id=%s", (org_id, lead))
    for fn, args in [(triage.status, ()), (triage.claim, (str(uuid4()),))]:
        with pytest.raises(PermissionError, match="Portfolio access"):
            fn(pg_conn, org_id, lead, *args)


def test_target_pages_are_bounded_and_task_field_proposals_keep_old_value(pg_conn, org_id, lead):
    mid = message(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    tasks = []
    for index in range(51):
        tasks.append(str(pg_conn.execute("INSERT INTO tasks(project_id,title,status,due_date) "
            "VALUES (%s,%s,'not_started','2027-05-01') RETURNING id", (p["project_id"], f"Task {index}")).fetchone()["id"]))
    page = triage.targets(pg_conn, org_id, lead, p["project_id"])
    assert len(page["tasks"]) == 50 and page["next_after_task_id"]
    tail = triage.targets(pg_conn, org_id, lead, p["project_id"], page["next_after_task_id"])
    assert len(tail["tasks"]) == 1 and tail["next_after_task_id"] is None
    assert {str(t["id"]) for t in page["tasks"]+tail["tasks"]} == set(tasks)
    task_proposal = {**p,"task_id":tasks[0],"field":"due_date"}
    result = submit(pg_conn, org_id, lead, first(pg_conn, org_id, lead), outcome="proposals", proposals=[task_proposal])
    row = pg_conn.execute("SELECT target_type,target_id,current_value FROM state_change_proposals WHERE id=%s",
                          (result["proposal_ids"][0],)).fetchone()
    assert row["target_type"] == "task" and str(row["target_id"]) == tasks[0] and row["current_value"] == "2027-05-01"


def test_mcp_read_scope_cannot_claim_and_revoked_identity_cannot_read(pg_conn, org_id, lead):
    from pmo_agents.mcp_server import build_server
    message(pg_conn, org_id)
    app = build_server(connect=lambda: nullcontext(pg_conn), identity=lambda: (org_id, lead, frozenset({"read"})))

    def call(name, args=None):
        return json.loads(asyncio.run(app.call_tool(name, args or {})).content[0].text)

    assert call("get_triage_status")["pending"] == 1
    assert "error" in call("claim_triage_updates", {"request_id": str(uuid4())})
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, lead))
    assert "error" in call("get_triage_status")


def test_mcp_claim_rejects_stale_card_organization(pg_conn, org_id, lead):
    from pmo_agents.mcp_server import build_server
    message(pg_conn, org_id)
    app = build_server(org_id, lead, connect=lambda: nullcontext(pg_conn))
    result = asyncio.run(app.call_tool("claim_triage_updates", {
        "request_id":str(uuid4()),"expected_org_id":str(uuid4())}))
    assert "organization changed" in json.loads(result.content[0].text)["error"]
    assert triage.status(pg_conn, org_id, lead, now=NOW)["leased"] == 0


def test_two_database_sessions_do_not_claim_the_same_uncommitted_source():
    """One worker holds its transaction open while another scans with SKIP LOCKED."""
    import psycopg
    from psycopg.rows import dict_row
    org, user1, user2 = None, None, None
    with psycopg.connect(settings.test_database_url, row_factory=dict_row) as a, \
         psycopg.connect(settings.test_database_url, row_factory=dict_row) as b:
        try:
            org = str(a.execute("INSERT INTO orgs(name) VALUES ('Concurrent triage test') RETURNING id").fetchone()["id"])
            user1, user2 = other_member(a, org), other_member(a, org)
            message(a, org)
            a.commit()
            a.execute("SET LOCAL lock_timeout='2s'")
            b.execute("SET LOCAL lock_timeout='2s'")
            assert len(triage.claim(a, org, user1, str(uuid4()), now=NOW)["items"]) == 1
            assert triage.claim(b, org, user2, str(uuid4()), now=NOW)["items"] == []
        finally:
            a.rollback()
            b.rollback()
            if org:
                a.execute("DELETE FROM orgs WHERE id=%s", (org,))
            for user in (user1, user2):
                if user:
                    a.execute("DELETE FROM users WHERE id=%s", (user,))
            a.commit()


def chunk(conn, org, user, item, index, **kwargs):
    return triage.read_chunk(conn, org, user, item["lease_id"], item["source_revision"], index,
                             now=kwargs.pop("now", NOW), **kwargs)


def test_long_source_requires_all_delivered_chunks_and_explicit_final_result(pg_conn, org_id, lead):
    # Unicode offsets are code points, not UTF-8 bytes. The supported change is in the tail.
    body = "😀" * 24000 + "Testing moves to May 15."
    mid = message(pg_conn, org_id, body)
    p = proposal(pg_conn, org_id)
    item = first(pg_conn, org_id, lead, limit=1)
    assert item["message_id"] == mid and item["chunk"]["count"] == 3
    assert len(item["quoted_source_data"]["body"]) == triage.MAX_BODY
    assert item["delivered_chunks"] == [0] and item["next_chunk_index"] == 1
    with pytest.raises(ValueError, match="Fetch every"):
        submit(pg_conn, org_id, lead, item, outcome="proposals", proposals=[p])
    tail = chunk(pg_conn, org_id, lead, item, 2)  # Out-of-order reads cannot skip the middle.
    assert tail["next_chunk_index"] == 1 and tail["quoted_source_data"]["body"].endswith(p["quote"])
    with pytest.raises(ValueError, match="Fetch every"):
        submit(pg_conn, org_id, lead, item)
    middle = chunk(pg_conn, org_id, lead, item, 1)
    assert middle["next_chunk_index"] is None and middle["delivered_chunks"] == [0, 1, 2]
    assert item["quoted_source_data"]["body"][-1000:] == middle["quoted_source_data"]["body"][:1000]
    rebuilt = item["quoted_source_data"]["body"] + middle["quoted_source_data"]["body"][1000:] + tail["quoted_source_data"]["body"][1000:]
    assert rebuilt == body
    assert chunk(pg_conn, org_id, lead, item, 1) == middle  # Stable delivery retry.
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 1
    req = str(uuid4())
    saved = submit(pg_conn, org_id, lead, item, request_id=req, outcome="proposals", proposals=[p])
    assert saved == submit(pg_conn, org_id, lead, item, request_id=req, outcome="proposals", proposals=[p], now=NOW+timedelta(days=1))
    refs = pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id=%s", (saved["proposal_ids"][0],)).fetchone()["evidence_refs"]
    import hashlib
    assert refs[0]["source_body_hash"] == hashlib.sha256(body.encode()).hexdigest()
    assert refs[0]["excerpt"] == p["quote"]
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 0


def test_long_source_reclaim_resets_coverage_and_old_lease_cannot_continue(pg_conn, org_id, lead):
    message(pg_conn, org_id, "x" * 25000)
    old = first(pg_conn, org_id, lead, limit=1)
    chunk(pg_conn, org_id, lead, old, 1)
    second = other_member(pg_conn, org_id)
    with pytest.raises(ValueError, match="expired"):
        chunk(pg_conn, org_id, lead, old, 2, now=NOW+timedelta(minutes=15))
    new = triage.claim(pg_conn, org_id, second, str(uuid4()), 1, now=NOW+timedelta(minutes=16))["items"][0]
    assert new["lease_id"] != old["lease_id"] and new["delivered_chunks"] == [0]
    with pytest.raises(ValueError, match="unavailable"):
        chunk(pg_conn, org_id, lead, old, 2)
    with pytest.raises(ValueError, match="Fetch every"):
        submit(pg_conn, org_id, second, new, now=NOW+timedelta(minutes=16))


@pytest.mark.parametrize("change", ["body", "identity", "retired", "permission", "membership"])
def test_chunk_continuation_rechecks_source_and_identity(pg_conn, org_id, lead, change):
    mid = message(pg_conn, org_id, "x" * 13000)
    item = first(pg_conn, org_id, lead)
    if change == "body":
        pg_conn.execute("UPDATE inbox_messages SET body=body || 'edited' WHERE id=%s", (mid,))
    elif change == "identity":
        pg_conn.execute("UPDATE inbox_messages SET author='Changed author' WHERE id=%s", (mid,))
    elif change == "retired":
        pg_conn.execute("UPDATE inbox_messages SET source_state='deleted' WHERE id=%s", (mid,))
    elif change == "permission":
        pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    else:
        pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, lead))
    with pytest.raises((PermissionError, ValueError), match="changed|unavailable|Portfolio access"):
        chunk(pg_conn, org_id, lead, item, 1)


@pytest.mark.parametrize("index", [-1, 2, True, 1.0, "1"])
def test_invalid_chunk_index_does_not_record_coverage(pg_conn, org_id, lead, index):
    message(pg_conn, org_id, "x" * 13000)
    item = first(pg_conn, org_id, lead)
    with pytest.raises(ValueError, match="chunk index"):
        chunk(pg_conn, org_id, lead, item, index)
    coverage = pg_conn.execute("SELECT delivered_chunks FROM assistant_triage_entries WHERE id=%s", (item["lease_id"],)).fetchone()
    assert coverage["delivered_chunks"] == [0]


def test_chunk_limits_and_counts_keep_unclaimable_source_visible(pg_conn, org_id, lead):
    short = message(pg_conn, org_id, "x" * triage.MAX_BODY)
    long = message(pg_conn, org_id, "x" * triage.MAX_SOURCE)
    blocked = message(pg_conn, org_id, "x" * (triage.MAX_SOURCE+1))
    info = triage.status(pg_conn, org_id, lead, now=NOW)
    assert info["pending"] == 3 and info["chunked"] == 1 and info["oversized"] == 1
    batch = triage.claim(pg_conn, org_id, lead, str(uuid4()), 5, now=NOW)
    items = {i["message_id"]: i for i in batch["items"]}
    assert set(items) == {short, long} and blocked not in items
    assert items[short]["chunk"]["count"] == 1
    assert items[long]["chunk"]["count"] == 11
    assert all(len(i["quoted_source_data"]["body"]) <= triage.MAX_BODY for i in items.values())


def test_other_identity_and_read_only_grant_cannot_fetch_claimed_chunks(pg_conn, org_id, lead):
    from pmo_agents.mcp_server import build_server
    message(pg_conn, org_id, "x" * 13000)
    item = first(pg_conn, org_id, lead)
    second = other_member(pg_conn, org_id)
    with pytest.raises(ValueError, match="unavailable"):
        chunk(pg_conn, org_id, second, item, 1)
    with pytest.raises(PermissionError):
        chunk(pg_conn, str(uuid4()), lead, item, 1)
    app = build_server(connect=lambda:nullcontext(pg_conn), identity=lambda:(org_id,lead,frozenset({"read"})))
    result = asyncio.run(app.call_tool("read_triage_chunk", {"lease_id":item["lease_id"],
        "source_revision":item["source_revision"], "chunk_index":1}))
    assert "error" in json.loads(result.content[0].text)
    assert pg_conn.execute("SELECT delivered_chunks FROM assistant_triage_entries WHERE id=%s", (item["lease_id"],)).fetchone()["delivered_chunks"] == [0]


def test_overlap_or_conflicting_proposals_do_not_create_duplicate_field_changes(pg_conn, org_id, lead):
    message(pg_conn, org_id, "x" * 11500 + "Testing moves to May 15." + "y" * 2000)
    p = proposal(pg_conn, org_id)
    item = first(pg_conn, org_id, lead)
    chunk(pg_conn, org_id, lead, item, 1)
    with pytest.raises(ValueError, match="Reconcile"):
        submit(pg_conn, org_id, lead, item, outcome="proposals", proposals=[p, p])
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id=%s", (org_id,)).fetchone()["n"] == 0
    assert triage.status(pg_conn, org_id, lead, now=NOW)["pending"] == 1
