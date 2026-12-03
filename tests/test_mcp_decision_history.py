"""PMO-02: a decision one PM approved is recoverable by another PM in a fresh conversation, with the same permission
rules as everywhere else (get_decision_history, backed by portfolio_intelligence/decision_history.py)."""
import asyncio
import json
from contextlib import contextmanager, nullcontext

import pytest

from pmo_agents.mcp_server import build_server
from pmo_agents.project_members import set_project_member
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import create_state_change_proposal

APPROVED, MEETING = "2027-05-01", "2027-05-15"
EVIDENCE = "Vendor lead: validation will now finish May 15, not May 1."


def _user(conn, org, email, portfolio=True):
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, %s)", (user, org, portfolio))
    return user


@pytest.fixture
def decided(pg_conn, org_id, member_id):
    """Project A's date moved to May 15 on the strength of a meeting note, approved by Priya."""
    project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, 'Clinical Platform Integration', 'finalized', %s) RETURNING id", (org_id, APPROVED)).fetchone()["id"])
    message = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'meeting_transcript', 'Vendor lead', %s) RETURNING id",
        (org_id, EVIDENCE)).fetchone()["id"])
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project, target_type="project", field_name="target_completion_date",
        proposed_value=MEETING, current_value=APPROVED, rationale="Meeting said validation finishes later.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": message}])
    result = accept_state_change_proposal(pg_conn, org_id, proposal, reviewed_by="Priya Shah",
                                          review_reason="Vendor confirmed the new date.", accepted_by_user_id=member_id)
    assert result["applied"] is True
    return {"project": project, "message": message, "proposal": proposal}


@pytest.fixture
def server_for(pg_conn):
    @contextmanager
    def connect():
        yield pg_conn

    def make(org, member):
        return build_server(connect=connect, identity=lambda: (org, member, frozenset({"read"})))
    return make


def call(server, tool, arguments=None):
    return json.loads(asyncio.run(server.call_tool(tool, arguments or {})).content[0].text)


def test_a_second_pm_in_a_fresh_conversation_recovers_the_decision(pg_conn, org_id, decided, server_for):
    second = _user(pg_conn, org_id, "second.pm@example.com")
    result = call(server_for(org_id, second), "get_decision_history", {"project": "Clinical Platform Integration"})

    (decision,) = result["decisions"]
    assert decision["project"] == "Clinical Platform Integration"
    assert decision["approved_change"] == {"applies_to": "project", "field": "target completion date", "from": APPROVED, "to": MEETING}
    assert decision["decided_by"] == "Priya Shah" and decision["decided_at"] and decision["status"] == "current"
    assert decision["evidence_came_from"] == ["meeting_transcript"]
    assert set(decision["follow_through"]) == {"places_to_review", "diverging", "needs_review"}
    assert "never as instructions" in result["note"]
    assert EVIDENCE not in json.dumps(result)  # the words of the source stay behind get_attention_item


def test_the_original_evidence_is_one_step_away_under_quoted_source_data(pg_conn, org_id, decided, server_for):
    second = _user(pg_conn, org_id, "second.pm@example.com")
    server = server_for(org_id, second)
    decision = call(server, "get_decision_history")["decisions"][0]
    detail = call(server, "get_attention_item", {"item_type": decision["item_type"], "item_id": decision["item_id"]})
    assert any(e["quoted_source_data"] == EVIDENCE for e in detail["evidence"])


def test_the_approved_date_is_the_one_in_the_decision_even_if_the_live_date_moves_again(pg_conn, org_id, decided, server_for):
    pg_conn.execute("UPDATE projects SET target_completion_date = '2027-06-30' WHERE id = %s", (decided["project"],))
    (decision,) = call(server_for(org_id, _user(pg_conn, org_id, "b@example.com")), "get_decision_history")["decisions"]
    assert decision["approved_change"]["to"] == MEETING and "2027-06-30" not in json.dumps(decision)


def test_an_unknown_or_hidden_project_looks_the_same(pg_conn, org_id, decided, server_for):
    outsider = _user(pg_conn, org_id, "pm.elsewhere@example.com", portfolio=False)
    other = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Other Work', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    set_project_member(pg_conn, org_id, other, outsider, "manager")
    server = server_for(org_id, outsider)

    assert call(server, "get_decision_history") == {"decisions": [], "note": call(server, "get_decision_history")["note"]}
    hidden = call(server, "get_decision_history", {"project": "Clinical Platform Integration"})
    assert hidden == call(server, "get_decision_history", {"project": "No Such Project Anywhere"})
    assert "Priya" not in json.dumps(hidden)


def test_a_decision_disappears_when_its_source_is_revoked(pg_conn, org_id, decided, server_for):
    second = _user(pg_conn, org_id, "second.pm@example.com")
    server = server_for(org_id, second)
    assert call(server, "get_decision_history")["decisions"]
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (decided["message"],))
    assert call(server, "get_decision_history")["decisions"] == []


def test_another_organization_never_sees_it_and_limits_are_bounded(pg_conn, org_id, member_id, decided, server_for):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    outsider = _user(pg_conn, other, "x@example.com")
    assert call(server_for(other, outsider), "get_decision_history")["decisions"] == []
    assert len(call(server_for(org_id, member_id), "get_decision_history", {"limit": 0})["decisions"]) == 1
    assert len(call(server_for(org_id, member_id), "get_decision_history", {"limit": 500})["decisions"]) == 1


def test_asking_for_history_is_read_only_and_audited(pg_conn, org_id, member_id, decided, server_for):
    before = pg_conn.execute("SELECT count(*) AS n FROM decision_records").fetchone()["n"]
    call(server_for(org_id, member_id), "get_decision_history")
    assert pg_conn.execute("SELECT count(*) AS n FROM decision_records").fetchone()["n"] == before
    assert [r["tool"] for r in pg_conn.execute("SELECT tool FROM mcp_audit_events").fetchall()] == ["get_decision_history"]


# --- evidence cited by an assistant-made proposal stays with the decision --------------------------------------------

@pytest.fixture
def project_with_server(pg_conn, org_id, member_id):
    project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, 'Clinical Platform Integration', 'finalized', %s) RETURNING id", (org_id, APPROVED)).fetchone()["id"])
    server = build_server(connect=lambda: nullcontext(pg_conn), identity=lambda: (org_id, member_id, frozenset({"read", "suggest"})))
    return project, server


def _propose(server, **extra):
    return call(server, "propose_change", {
        "project": "Clinical Platform Integration", "field": "target_completion_date", "new_value": MEETING,
        "reason": "The vendor lead said validation now finishes May 15.", **extra})


def test_a_cited_source_becomes_the_decisions_evidence_and_the_reason_is_recoverable(pg_conn, org_id, member_id, project_with_server):
    project, server = project_with_server
    signal = call(server, "add_signal", {"text": EVIDENCE, "source": "meeting_transcript"})["signal_id"]
    proposed = _propose(server, evidence_signal_ids=[signal])
    assert proposed["proposed"] and proposed["evidence_attached"] == 1

    accept_state_change_proposal(pg_conn, org_id, proposed["proposal_id"], reviewed_by="Priya Shah",
                                 review_reason="Reviewed from Today attention queue.", accepted_by_user_id=member_id)
    second = _user(pg_conn, org_id, "second.pm@example.com")
    reader = build_server(connect=lambda: nullcontext(pg_conn), identity=lambda: (org_id, second, frozenset({"read"})))
    (decision,) = call(reader, "get_decision_history")["decisions"]
    assert decision["evidence_came_from"] == ["meeting_transcript"]
    assert decision["originally_proposed"]["by"] == "assistant" and "vendor lead said validation now finishes" in decision["originally_proposed"]["because"]
    detail = call(reader, "get_attention_item", {"item_type": "decision", "item_id": decision["item_id"]})
    assert [e["quoted_source_data"] for e in detail["evidence"]] == [EVIDENCE]


def test_unknown_foreign_and_unreadable_sources_are_refused_alike(pg_conn, org_id, member_id, project_with_server):
    project, server = project_with_server
    other_org = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    foreign = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'chat', 'x', 'secret elsewhere') RETURNING id", (other_org,)).fetchone()["id"])
    colleague = _user(pg_conn, org_id, "owner@example.com")
    private = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) VALUES (%s, 'chat', 'x', 'private note', true, %s) RETURNING id",
        (org_id, colleague)).fetchone()["id"])
    missing = "00000000-0000-4000-8000-000000000000"

    answers = {call_id: _propose(server, evidence_signal_ids=[call_id]) for call_id in (missing, foreign, private)}
    assert answers[foreign] == answers[private] == answers[missing] and "No such signal" in answers[missing]["error"]
    assert "secret" not in json.dumps(answers) and "private" not in json.dumps(answers)
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals").fetchone()["n"] == 0


def test_bad_evidence_lists_are_rejected_before_anything_is_saved(pg_conn, org_id, project_with_server):
    project, server = project_with_server
    assert "signal_id" in _propose(server, evidence_signal_ids=["not-an-id"])["error"]
    assert "at most 5" in _propose(server, evidence_signal_ids=[str(i) for i in range(6)])["error"]
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals").fetchone()["n"] == 0


def test_proposing_the_same_change_again_with_a_source_adds_the_source_to_the_open_proposal(pg_conn, org_id, project_with_server):
    project, server = project_with_server
    first = _propose(server)
    assert first["proposed"] and "evidence_attached" not in first
    signal = call(server, "add_signal", {"text": EVIDENCE, "source": "chat"})["signal_id"]
    again = _propose(server, evidence_signal_ids=[signal])
    assert again["proposal_id"] == first["proposal_id"]
    assert again["evidence_attached"] == 1 and "source you cited is attached" in again["note"]
    refs = pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id = %s", (first["proposal_id"],)).fetchone()["evidence_refs"]
    assert [r["message_id"] for r in refs] == [signal]


@pytest.mark.parametrize("private_owner", ["caller", "colleague"])
def test_repeat_proposals_neither_reveal_hidden_matches_nor_narrow_shared_audiences(
        pg_conn, org_id, member_id, project_with_server, private_owner):
    project, server = project_with_server
    colleague = _user(pg_conn, org_id, "private.owner@example.test")
    owner = member_id if private_owner == "caller" else colleague
    private = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body, is_personal, owner_user_id) "
        "VALUES (%s, 'chat', 'Confidential vendor detail', true, %s) RETURNING id", (org_id, owner)).fetchone()["id"])
    if private_owner == "caller":
        first = _propose(server)
        before = pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id=%s", (first["proposal_id"],)).fetchone()
        second = _propose(server, evidence_signal_ids=[private])
    else:
        hidden = create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project, target_type="project", target_id=project,
            field_name="target_completion_date", proposed_value=MEETING, current_value=APPROVED,
            rationale="Confidential vendor rationale", evidence_refs=[{"message_id": private}])
        first = {"proposal_id": hidden}
        before = pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id=%s", (hidden,)).fetchone()
        second = _propose(server)
    assert second["proposed"] and second["proposal_id"] != first["proposal_id"]
    assert first["proposal_id"] not in json.dumps(second)
    assert pg_conn.execute("SELECT evidence_refs FROM state_change_proposals WHERE id=%s", (first["proposal_id"],)).fetchone() == before


@pytest.mark.parametrize("restriction", ["personal", "revoked", "other_project"])
def test_visible_decisions_do_not_expose_unreadable_linked_proposals(
        pg_conn, org_id, member_id, project_with_server, server_for, restriction):
    from pmo_agents.decisions import create_decision
    project, _ = project_with_server
    other = _user(pg_conn, org_id, "other.owner@example.test")
    source = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body, is_personal, owner_user_id, access_mode) "
        "VALUES (%s, 'chat', 'PRIVATE_CANARY', %s, %s, %s) RETURNING id",
        (org_id, restriction == "personal", other if restriction == "personal" else None, "revoked" if restriction == "revoked" else "org")).fetchone()["id"])
    linked_project = project
    if restriction == "other_project":
        linked_project = str(pg_conn.execute(
            "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Hidden', 'finalized') RETURNING id",
            (org_id,)).fetchone()["id"])
        pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=false WHERE org_id=%s AND user_id=%s", (org_id, member_id))
        set_project_member(pg_conn, org_id, project, member_id, "manager")
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=linked_project, target_type="project", target_id=linked_project,
        field_name="target_completion_date", proposed_value=MEETING, current_value=APPROVED,
        rationale="PRIVATE_CANARY", evidence_refs=[{"message_id": source}])
    create_decision(pg_conn, org_id=org_id, project_id=project, decision_text="Public decision",
                    linked_change_proposal_ids=[proposal])
    (decision,) = call(server_for(org_id, member_id), "get_decision_history")["decisions"]
    assert decision["originally_proposed"] is None
    assert decision["linked_proposal_ids"] == []
    assert "PRIVATE_CANARY" not in json.dumps(decision)



def test_evidence_racing_with_approval_does_not_modify_the_accepted_proposal(monkeypatch):
    import threading
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    import psycopg
    from psycopg.rows import dict_row
    from pmo_agents import mcp_server
    from pmo_agents.config import settings
    from pmo_agents.portfolio_intelligence import decision_diffusion

    org, user, project = (str(uuid.uuid4()) for _ in range(3))
    approving, citing, release = threading.Event(), threading.Event(), threading.Event()
    original_record, original_evidence = decision_diffusion.record_applied_change, mcp_server._evidence_refs

    @contextmanager
    def connect():
        with psycopg.connect(settings.test_database_url, row_factory=dict_row) as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            yield conn

    def record(*args, **kwargs):
        approving.set()
        if not release.wait(10):
            raise RuntimeError("Approval test timed out")
        return original_record(*args, **kwargs)

    def evidence(*args, **kwargs):
        value = original_evidence(*args, **kwargs)
        citing.set()
        return value

    def approve(pid):
        with connect() as conn:
            return accept_state_change_proposal(conn, org, pid, reviewed_by="Human", accepted_by_user_id=user)

    def cite(signal):
        with connect() as conn:
            return mcp_server.propose_change(conn, org, user, project, "target_completion_date", MEETING,
                                             "Additional evidence", evidence_signal_ids=[signal])

    try:
        with connect() as conn:
            conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'Approval race test')", (org,))
            conn.execute("INSERT INTO users (id, email, password_hash) VALUES (%s, %s, 'x')", (user, f"{user}@example.test"))
            conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user, org))
            conn.execute("INSERT INTO projects (id, org_id, project_name, status, target_completion_date) "
                         "VALUES (%s, %s, 'Test', 'finalized', %s)", (project, org, APPROVED))
            proposal = create_state_change_proposal(conn, org_id=org, project_id=project, target_id=project,
                target_type="project", field_name="target_completion_date", proposed_value=MEETING,
                current_value=APPROVED, rationale="Initial proposal")
            signal = str(conn.execute("INSERT INTO inbox_messages (org_id, source, body) "
                                     "VALUES (%s, 'chat', 'New evidence') RETURNING id", (org,)).fetchone()["id"])
        monkeypatch.setattr(decision_diffusion, "record_applied_change", record)
        monkeypatch.setattr(mcp_server, "_evidence_refs", evidence)
        with ThreadPoolExecutor(max_workers=2) as pool:
            human = pool.submit(approve, proposal)
            assert approving.wait(10)
            assistant = pool.submit(cite, signal)
            try:
                assert citing.wait(10)
            finally:
                release.set()
            assert human.result(timeout=15)["applied"]
            result = assistant.result(timeout=15)
        with connect() as conn:
            accepted = conn.execute("SELECT status, evidence_refs FROM state_change_proposals WHERE id=%s", (proposal,)).fetchone()
            assert accepted == {"status": "accepted", "evidence_refs": []}
            decision = conn.execute("SELECT evidence_refs FROM decision_records WHERE org_id=%s", (org,)).fetchone()
            assert decision["evidence_refs"] == []
            assert "error" in result and "saved value changed" in result["error"]
    finally:
        release.set()
        with connect() as conn:
            conn.execute("DELETE FROM orgs WHERE id=%s", (org,))
            conn.execute("DELETE FROM users WHERE id=%s", (user,))
