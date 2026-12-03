"""The portfolio reasoning pass: one call over the evidence an audience may read decides the findings,
and privacy is enforced in code around it -- never left to the prompt."""

import json

import pytest

from pmo_agents import portfolio_reasoning as pr
from pmo_agents.llm_client import LLMTurnResult, ToolCall
from pmo_agents.portfolio_intelligence import source_rechecks
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project


class Model:
    """Answers with `report(turn)` and records every turn it was shown."""

    def __init__(self, report):
        self.report = report
        self.turns = []

    def send(self, system, messages, tools):
        turn = _merged(messages[0]["content"])
        self.turns.append(turn)
        body = self.report(turn)
        call = ToolCall(id="r1", name="report_insights", input=body if isinstance(body, dict) else {"insights": body})
        return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=10, output_tokens=5)


def _merged(blocks):
    """The pass's request blocks (record, evidence seen before, what's new) read back as one turn."""
    parts = [json.loads(b["text"]) for b in blocks]
    seen = [p["evidence_seen_before"] for p in parts if "evidence_seen_before" in p]
    stable, volatile = parts[0], parts[-1]
    return {**stable, **volatile, "evidence": seen + volatile["evidence_new_since_last_pass"]}


def _owner(conn, org):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES ('pr-owner@example.com', 'x') RETURNING id").fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (uid, org))
    return uid


def _message(conn, org, body, project=None, owner=None, **state):
    mid = str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id, access_mode, source_state) "
        "VALUES (%s, 'email', 'Dana', %s, %s, %s, %s, %s) RETURNING id",
        (org, body, owner is not None, owner, state.get("access_mode", "org"), state.get("source_state", "current")),
    ).fetchone()["id"])
    if project:
        conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (project, mid))
    return mid


def _label(turn, text):
    return next(e["label"] for e in turn["evidence"] if e["text"] == text)


def _insight(key, *labels, projects=(), headline="Vega launch at risk from the Orion slip"):
    return {"key": key, "headline": headline, "why": "Orion now lands after Vega needs it.",
            "action": "Coordinate the two teams.", "severity": "high", "projects": list(projects), "evidence": list(labels),
            "threatens": {"kind": "date", "what": "the Vega launch"}}


ORION = "Orion API delivery moved to Oct 20."
VEGA = "Vega launch is Oct 15 and needs the Orion API."


@pytest.fixture()
def portfolio(pg_conn, org_id):
    vega, orion = seed_project(pg_conn, org_id, "Vega", status="finalized"), seed_project(pg_conn, org_id, "Orion", status="finalized")
    _message(pg_conn, org_id, VEGA, vega)
    _message(pg_conn, org_id, ORION, orion)
    return vega, orion


def test_one_pass_reads_sources_together_and_writes_a_cited_finding(pg_conn, org_id, portfolio):
    vega, orion = portfolio
    owner = _owner(pg_conn, org_id)
    model = Model(lambda t: [_insight("orion-vega", _label(t, VEGA), _label(t, ORION), "E99", projects=["Vega"])])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["open"] == 1 and result["dropped"] == 0
    turn = model.turns[0]
    assert {e["text"] for e in turn["evidence"]} == {VEGA, ORION}
    assert {p for e in turn["evidence"] for p in e["projects"]} == {"Vega", "Orion"}
    [item] = AttentionView(pg_conn, org_id, owner).queue(limit=10)
    assert item["kind"] == pr.FINDING_TYPE and item["headline"].startswith("Vega launch at risk")
    assert set(item["project_ids"]) == {vega, orion}          # named project plus each cited source's project
    detail = AttentionView(pg_conn, org_id, owner).item("finding", str(item["id"]))
    assert {e["text"] for e in detail["evidence"]} >= {VEGA, ORION}


def test_unchanged_input_costs_nothing_and_unsupported_findings_are_dropped(pg_conn, org_id, portfolio):
    model = Model(lambda t: [_insight("k", _label(t, ORION)), _insight("made-up", "E42"), _insight("k", _label(t, VEGA))])
    first = pr.run_pass(pg_conn, org_id, llm_client=model)
    assert {k: first[k] for k in ("open", "resolved", "dropped", "rechecks_settled", "lost_evidence")} ==         {"open": 1, "resolved": 0, "dropped": 2, "rechecks_settled": 0, "lost_evidence": 0}
    assert pr.run_pass(pg_conn, org_id, llm_client=model) == {"skipped": "unchanged"}
    assert len(model.turns) == 1


def test_a_new_model_key_for_the_same_concern_reuses_the_original_finding(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    answers = iter([
        lambda t: [_insight("durable-key", _label(t, VEGA), _label(t, ORION), projects=["Vega"])],
        lambda t: [_insight("invented-new-key", _label(t, VEGA), _label(t, ORION), projects=["Vega"])],
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    _message(pg_conn, org_id, "Routine standup: no change to the launch dependency.", vega)

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    rows = pg_conn.execute(
        "SELECT id, evidence_refs FROM portfolio_findings WHERE org_id = %s AND finding_type = %s AND status = 'open'",
        (org_id, pr.FINDING_TYPE),
    ).fetchall()
    assert result["open"] == 1 and result["dropped"] == 0 and len(rows) == 1
    keys = {ref.get("insight_key") for ref in rows[0]["evidence_refs"] if isinstance(ref, dict) and ref.get("insight_key")}
    assert keys == {"durable-key"}


def _open(pg_conn, org_id):
    return pg_conn.execute(
        "SELECT headline FROM portfolio_findings WHERE org_id = %s AND finding_type = %s AND status = 'open'",
        (org_id, pr.FINDING_TYPE)).fetchall()


def test_one_concern_restated_in_other_words_stays_one_finding(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    restated = lambda t, key: {**_insight(key, _label(t, ORION), projects=["Vega"], headline="Orion slipped again"),
                               "why": "The API now lands five days late.", "threatens": {"kind": "date", "what": "The Vega launch."}}
    answers = iter([
        lambda t: [_insight("slip", _label(t, VEGA), _label(t, ORION), projects=["Vega"]), restated(t, "slip-again")],
        lambda t: [restated(t, "third-key")],
    ])
    model = Model(lambda t: next(answers)(t))

    first = pr.run_pass(pg_conn, org_id, llm_client=model)
    assert first["open"] == 1 and first["dropped"] == 1 and len(_open(pg_conn, org_id)) == 1

    _message(pg_conn, org_id, "Routine standup: nothing new.", vega)
    pr.run_pass(pg_conn, org_id, llm_client=model)
    assert len(_open(pg_conn, org_id)) == 1          # a later pass with a new key updates it, not a second card


def test_two_causes_from_different_sources_threatening_the_same_thing_stay_separate(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    staffing = "Vega's only release engineer is on leave Oct 13-17."
    _message(pg_conn, org_id, staffing, vega)
    model = Model(lambda t: [
        _insight("orion-slip", _label(t, ORION), projects=["Vega"]),
        {**_insight("no-release-engineer", _label(t, staffing), projects=["Vega"], headline="No release engineer at launch"),
         "why": "The only release engineer is away over the launch."},
    ])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["open"] == 2 and result["dropped"] == 0


def test_remarks_about_how_the_record_is_kept_never_become_findings(pg_conn, org_id, portfolio):
    model = Model(lambda t: [
        {**_insight("misdated", _label(t, VEGA)), "headline": "Evidence E1 is dated 2026-09-01 but describes a 7 Oct standup",
         "threatens": {"kind": "integrity", "what": "the dates in the record"}},
        {**_insight("untagged", _label(t, ORION)), "headline": "The Orion update carries no project tag",
         "threatens": {"kind": "integrity", "what": "the Orion record"}},
        _insight("slip", _label(t, VEGA), _label(t, ORION), projects=["Vega"]),
    ])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["open"] == 1 and result["held_back"] == {"record_keeping": 2}
    assert [r["headline"] for r in _open(pg_conn, org_id)] == ["Vega launch at risk from the Orion slip"]


def test_a_date_the_evidence_expects_early_is_not_at_risk_and_one_it_expects_late_is(pg_conn, org_id, portfolio):
    dated = lambda t, key, expected: {**_insight(key, _label(t, VEGA), _label(t, ORION), projects=["Vega"], headline=key),
                                      "why": key, "threatens": {"kind": "date", "what": key, "due": "2026-10-15", "expected": expected}}
    model = Model(lambda t: [dated(t, "six days in hand", "2026-10-09"), dated(t, "lands on the day", "2026-10-15"),
                             dated(t, "five days late", "2026-10-20"), dated(t, "no usable date", "soon")])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["held_back"] == {"date_not_at_risk": 1}
    assert sorted(r["headline"] for r in _open(pg_conn, org_id)) == ["five days late", "lands on the day", "no usable date"]


def test_a_dismissed_concern_comes_back_only_with_a_new_source(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    reworded = lambda t, *labels: {**_insight("another-key", *labels, projects=["Vega"], headline="Orion slip hits Vega"),
                                   "why": "Said another way."}
    later = "Orion API delivery moved again, to Oct 27."
    answers = iter([
        lambda t: [_insight("slip", _label(t, VEGA), _label(t, ORION), projects=["Vega"])],
        lambda t: [reworded(t, _label(t, ORION))],
        lambda t: [reworded(t, _label(t, ORION), _label(t, later))],
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    pg_conn.execute("UPDATE portfolio_findings SET status = 'dismissed' WHERE org_id = %s AND finding_type = %s",
                    (org_id, pr.FINDING_TYPE))

    _message(pg_conn, org_id, "Routine standup: nothing new.", vega)
    again = pr.run_pass(pg_conn, org_id, llm_client=model)
    assert again["open"] == 0 and again["held_back"] == {"already_reviewed": 1}

    _message(pg_conn, org_id, later, vega)
    assert pr.run_pass(pg_conn, org_id, llm_client=model)["open"] == 1


def test_omitting_a_tracked_finding_does_not_resolve_it(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    answers = iter([
        lambda t: [_insight("orion-vega", _label(t, ORION))],
        lambda t: [],
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    _message(pg_conn, org_id, "Routine standup: no new dependency update.", vega)

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["resolved"] == 0 and result["open"] == 1
    row = pg_conn.execute(
        "SELECT status, resolved_at FROM portfolio_findings WHERE finding_type = %s", (pr.FINDING_TYPE,)
    ).fetchone()
    assert row["status"] == "open" and row["resolved_at"] is None


def test_a_tracked_finding_resolves_only_with_cited_current_evidence(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    resolution = "Orion delivered the API early, on Oct 9."
    answers = iter([
        lambda t: [_insight("orion-vega", _label(t, ORION))],
        lambda t: {"insights": [], "resolved": [{"key": "orion-vega", "evidence": [_label(t, resolution)]}]},
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    resolution_id = _message(pg_conn, org_id, resolution, vega)

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["resolved"] == 1 and result["open"] == 0 and result["resolution_dropped"] == 0
    row = pg_conn.execute(
        "SELECT status, resolved_at, evidence_refs FROM portfolio_findings WHERE finding_type = %s", (pr.FINDING_TYPE,)
    ).fetchone()
    assert row["status"] == "resolved" and row["resolved_at"] is not None
    assert {"inbox_message_id": resolution_id, "source": "email", "role": "resolution"} in row["evidence_refs"]


def test_an_uncited_resolution_is_ignored(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    answers = iter([
        lambda t: [_insight("orion-vega", _label(t, ORION))],
        lambda t: {"insights": [], "resolved": [{"key": "orion-vega", "evidence": ["E999"]}]},
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    _message(pg_conn, org_id, "Orion says the dependency is fixed.", vega)

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["resolved"] == 0 and result["open"] == 1 and result["resolution_dropped"] == 1
    assert pg_conn.execute(
        "SELECT status FROM portfolio_findings WHERE finding_type = %s", (pr.FINDING_TYPE,)
    ).fetchone()["status"] == "open"


def test_the_org_pass_never_reads_personal_restricted_withdrawn_or_retired_sources(pg_conn, org_id, member_id, portfolio):
    vega, _ = portfolio
    _message(pg_conn, org_id, "PERSONAL: Dana is out Oct 10-20.", vega, owner=member_id)
    _message(pg_conn, org_id, "RESTRICTED: margin is thin.", vega, access_mode="restricted")
    _message(pg_conn, org_id, "WITHDRAWN: legal hold.", vega, access_mode="revoked")
    _message(pg_conn, org_id, "OLD WORDING: Vega is fine.", vega, source_state="superseded")
    _message(pg_conn, org_id, "DELETED: never mind.", vega, source_state="deleted")
    pid = create_state_change_proposal(pg_conn, org_id=org_id, project_id=vega, target_type="risk", field_name="create",
                                       proposed_value={"description": "x"}, rationale="x")
    pg_conn.execute("INSERT INTO risk_register (project_id, risk_key, risk_description, still_open, evidence) "
                    "VALUES (%s, 'p', 'PERSONAL RISK: Dana burnout', true, %s::jsonb)",
                    (vega, json.dumps([{"inbox_message_id": _message(pg_conn, org_id, "personal note", owner=member_id)}])))
    model = Model(lambda t: [])

    pr.run_pass(pg_conn, org_id, llm_client=model)

    shown = json.dumps(model.turns[0])
    for secret in ("PERSONAL", "RESTRICTED", "WITHDRAWN", "OLD WORDING", "DELETED"):
        assert secret not in shown
    assert pid


def test_a_members_pass_adds_only_findings_resting_on_their_own_sources(pg_conn, org_id, member_id, portfolio):
    vega, _ = portfolio
    private = "Dana is out Oct 10-20, the Vega cutover week."
    _message(pg_conn, org_id, private, vega, owner=member_id)
    assert pr.audiences(pg_conn, org_id) == [pr.ORG, member_id]
    model = Model(lambda t: [_insight("cover", _label(t, private), _label(t, VEGA), headline="No cover for the cutover"),
                             _insight("orion-vega", _label(t, ORION))])

    result = pr.run_pass(pg_conn, org_id, member_id, llm_client=model)

    assert result["open"] == 1 and result["dropped"] == 1    # the shared-only one is the org pass's job
    assert [i["headline"] for i in AttentionView(pg_conn, org_id, member_id).queue(limit=10)] == ["No cover for the cutover"]
    assert AttentionView(pg_conn, org_id, _owner(pg_conn, org_id)).queue(limit=10) == []


def test_a_finding_whose_source_is_withdrawn_leaves_a_generic_card_and_is_never_shown_again(pg_conn, org_id, portfolio):
    owner = _owner(pg_conn, org_id)
    secret = "PRIVATE-73: the specialist is double-booked Oct 12."
    mid = _message(pg_conn, org_id, secret)
    model = Model(lambda t: [_insight("clash", _label(t, secret), headline="Specialist double-booked Oct 12")]
                  if any(e["text"] == secret for e in t["evidence"]) else [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))

    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 1
    pr.run_pass(pg_conn, org_id, llm_client=model)

    assert "Oct 12" not in json.dumps(model.turns[-1])
    [card] = AttentionView(pg_conn, org_id, owner).queue(limit=10)
    assert card["kind"] == "source_recheck" and "Oct 12" not in json.dumps(card, default=str)


def test_newer_evidence_settles_a_recheck_only_with_a_citation(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    old = _message(pg_conn, org_id, "Vendor schema is late; Vega is blocked.", vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [_insight("schema", _label(t, "Vendor schema is late; Vega is blocked."))]))
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'superseded' WHERE id = %s", (old,))
    source_rechecks.refresh(pg_conn, org_id)
    confirm = "Vega owner confirms the schema arrived and testing passed."
    _message(pg_conn, org_id, confirm, vega)
    model = Model(lambda t: {"insights": [], "settled_rechecks": [{"recheck": "R1", "evidence": []},
                                                                    {"recheck": "R1", "evidence": [_label(t, confirm)]}]})

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert model.turns[0]["rechecks"][0]["previously"] == ["Vega launch at risk from the Orion slip"]
    assert result["rechecks_settled"] == 1
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE finding_type = 'source_recheck' AND status = 'open'"
                           ).fetchone()["n"] == 0


def test_per_source_suggestions_stay_off_today_but_on_their_project_page(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    owner = _owner(pg_conn, org_id)
    create_state_change_proposal(pg_conn, org_id=org_id, project_id=vega, target_type="task", field_name="create",
                                 proposed_value={"title": "Deliver Orion API"}, rationale="x", proposed_by="evidence_extraction")
    view = AttentionView(pg_conn, org_id, owner)
    assert view.queue(limit=10) == [] and view.count() == 0
    [item] = view.queue(limit=10, project_ids=[vega], per_source=True)
    assert item["detail_type"] == "proposal" and view.can_see("proposal", item["id"])


def test_no_valid_report_after_a_retry_changes_nothing(pg_conn, org_id, portfolio):
    class Silent:
        calls = 0

        def send(self, **kw):
            Silent.calls += 1
            return LLMTurnResult(text="hm", tool_calls=[], stop_reason="end_turn", raw_content=[])

    with pytest.raises(pr.ReasoningFailure):
        pr.run_pass(pg_conn, org_id, llm_client=Silent())
    assert Silent.calls == pr.ATTEMPTS
    assert pr.agent_config.get_config(pg_conn, pr.AGENT, "state:org", org_id) is None


def test_a_failed_report_says_what_shape_it_had_but_not_its_text(pg_conn, org_id, portfolio):
    with pytest.raises(pr.ReasoningFailure, match="insights: str") as caught:
        pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": "SECRET not json"}))
    assert "SECRET" not in str(caught.value)


def test_a_vanished_duplicate_drops_its_citation_but_keeps_the_finding(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    forwarded = "Fwd: " + ORION
    copy = _message(pg_conn, org_id, forwarded, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [_insight("slip", _label(t, ORION), _label(t, forwarded))]))
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = %s", (copy,))

    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0
    model = Model(lambda t: [_insight("slip", _label(t, ORION))])
    pr.run_pass(pg_conn, org_id, llm_client=model)

    assert model.turns[0]["insights_you_are_tracking"][0]["evidence"] == [_label(model.turns[0], ORION)]
    row = pg_conn.execute("SELECT status, evidence_refs FROM portfolio_findings WHERE finding_type = %s",
                          (pr.FINDING_TYPE,)).fetchone()
    assert row["status"] == "open" and copy not in json.dumps(row["evidence_refs"])


def _grant(conn, org, message, *users):
    conn.execute("UPDATE inbox_messages SET access_mode = 'restricted' WHERE id = %s", (message,))
    for u in users:
        conn.execute("INSERT INTO source_access_grants (org_id, message_id, user_id) VALUES (%s, %s, %s)", (org, message, u))


def test_restricted_sources_are_reasoned_about_only_in_their_readers_passes(pg_conn, org_id, member_id, portfolio):
    vega, _ = portfolio
    owner = _owner(pg_conn, org_id)
    margin = "Vega margin is negative if the launch slips past Oct 18."
    _grant(pg_conn, org_id, _message(pg_conn, org_id, margin, vega), member_id)

    assert pr.audiences(pg_conn, org_id) == [pr.ORG, member_id]
    org_model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=org_model)
    assert "margin" not in json.dumps(org_model.turns[0])

    member_model = Model(lambda t: [_insight("margin", _label(t, margin), _label(t, ORION), headline="Slip turns Vega loss-making")])
    assert pr.run_pass(pg_conn, org_id, member_id, llm_client=member_model)["open"] == 1
    assert [i["headline"] for i in AttentionView(pg_conn, org_id, member_id).queue(limit=10)] == ["Slip turns Vega loss-making"]
    assert AttentionView(pg_conn, org_id, owner).queue(limit=10) == []


def test_a_personal_source_restricted_to_no_one_is_read_by_no_pass(pg_conn, org_id, member_id, portfolio):
    hidden = "Locked away even from its owner."
    _grant(pg_conn, org_id, _message(pg_conn, org_id, hidden, owner=member_id))
    assert pr.audiences(pg_conn, org_id) == [pr.ORG]
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, member_id, llm_client=model)
    assert hidden not in json.dumps(model.turns[0])


def test_a_members_pass_is_shown_what_everyone_already_has(pg_conn, org_id, member_id, portfolio):
    org_model = Model(lambda t: [_insight("orion-vega", _label(t, ORION))])
    pr.run_pass(pg_conn, org_id, llm_client=org_model)
    _message(pg_conn, org_id, "Dana: I'm out the week of Oct 13.", owner=member_id)
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, member_id, llm_client=model)
    assert model.turns[0]["already_reported_to_everyone"] == ["Vega launch at risk from the Orion slip"]
    assert "already_reported_to_everyone" not in org_model.turns[0]


def test_an_insight_is_dropped_if_its_source_is_withdrawn_while_the_model_answers(pg_conn, org_id, portfolio):
    owner = _owner(pg_conn, org_id)
    secret = "Specialist double-booked Oct 12."
    mid = _message(pg_conn, org_id, secret)

    def answer(turn):
        pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
        return [_insight("clash", _label(turn, secret), headline="Specialist double-booked Oct 12")]

    result = pr.run_pass(pg_conn, org_id, llm_client=Model(answer))
    assert result["open"] == 0 and result["dropped"] == 1
    assert AttentionView(pg_conn, org_id, owner).queue(limit=10) == []


# --- context over time and between projects ------------------------------------------------------

def _connection(conn, org, source, target, status, evidence, reviewer=None):
    conn.execute(
        "INSERT INTO execution_graph_relationships (org_id, source_project_id, target_project_id, relationship_type, "
        "identity_key, inference_key, description, evidence_refs, confidence, status, reviewed_by, reviewed_at) "
        "VALUES (%s, %s, %s, 'dependency', %s, %s, %s, %s::jsonb, 0.8, %s, %s, CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END)",
        (org, source, target, f"{source}>{target}", f"{source}>{target}:{status}", f"{status} link",
         json.dumps([{"inbox_message_id": evidence}]),
         status, reviewer, reviewer),
    )


def test_the_pass_sees_confirmed_and_suggested_connections_but_not_rejected_or_private_ones(pg_conn, org_id, member_id, portfolio):
    vega, orion = portfolio
    atlas = seed_project(pg_conn, org_id, "Atlas", status="finalized")
    owner = _owner(pg_conn, org_id)
    shared = _message(pg_conn, org_id, "Vega consumes the Orion API.", vega)
    _connection(pg_conn, org_id, orion, vega, "verified", shared, owner)
    _connection(pg_conn, org_id, vega, atlas, "inferred", shared)
    _connection(pg_conn, org_id, atlas, orion, "rejected", shared, owner)
    _connection(pg_conn, org_id, orion, atlas, "inferred", _message(pg_conn, org_id, "private hint", owner=member_id))
    model = Model(lambda t: [])

    pr.run_pass(pg_conn, org_id, llm_client=model)

    links = {(c["from"], c["to"], c["status"]) for c in model.turns[0]["connections"]}
    assert links == {("Orion", "Vega", "confirmed"), ("Vega", "Atlas", "suggested, not confirmed")}


def test_the_pass_sees_open_tasks_except_hidden_or_privately_sourced_ones(pg_conn, org_id, member_id, portfolio):
    vega, orion = portfolio
    pg_conn.execute("INSERT INTO tasks (project_id, title, owner, due_date, status) VALUES "
                    "(%s, 'Cutover rehearsal', 'Priya', '2026-10-20', 'not_started'), "
                    "(%s, 'API hardening', 'Priya', '2026-10-21', 'in_progress'), "
                    "(%s, 'Old task', 'Sam', '2026-09-01', 'done')", (vega, orion, vega))
    pg_conn.execute("INSERT INTO tasks (project_id, title, owner, status, hidden_from_user_ids) "
                    "VALUES (%s, 'Hidden task', 'Lee', 'not_started', ARRAY[%s]::uuid[])", (vega, member_id))
    private_task = pg_conn.execute("INSERT INTO tasks (project_id, title, owner, status) VALUES (%s, 'Private task', 'Lee', "
                                   "'not_started') RETURNING id", (vega,)).fetchone()["id"]
    pg_conn.execute("INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id) VALUES (%s, 'email', 'x', 'x', %s)",
                    (private_task, _message(pg_conn, org_id, "my note", owner=member_id)))
    model = Model(lambda t: [])

    pr.run_pass(pg_conn, org_id, llm_client=model)

    assert {(t["task"], t["owner"]) for t in model.turns[0]["open_tasks"]} == {("Cutover rehearsal", "Priya"), ("API hardening", "Priya")}


def test_the_pass_remembers_earlier_approved_values_and_resolved_insights(pg_conn, org_id, portfolio):
    from pmo_agents.decisions import create_decision
    first = create_decision(pg_conn, org_id=org_id, decision_text="Approved: Vega launch is Oct 10")
    create_decision(pg_conn, org_id=org_id, decision_text="Approved: Vega launch is Oct 15", supersedes_id=first)
    recovered = "Orion is back on track."
    answers = iter([
        lambda t: [_insight("orion-vega", _label(t, ORION))],
        lambda t: {"insights": [], "resolved": [{"key": "orion-vega", "evidence": [_label(t, recovered)]}]},
        lambda t: [],
    ])
    model = Model(lambda t: next(answers)(t))
    pr.run_pass(pg_conn, org_id, llm_client=model)
    _message(pg_conn, org_id, recovered)
    pr.run_pass(pg_conn, org_id, llm_client=model)
    _message(pg_conn, org_id, "Orion slipped again.")
    pr.run_pass(pg_conn, org_id, llm_client=model)

    last = model.turns[-1]
    assert [d["decision"] for d in last["history"]["earlier_approved"]] == ["Approved: Vega launch is Oct 10"]
    assert last["approved_state"]["decisions"] == ["Approved: Vega launch is Oct 15"]
    assert [r["headline"] for r in last["history"]["recently_resolved_insights"]] == ["Vega launch at risk from the Orion slip"]
    assert last["last_pass"] is not None


def test_a_change_in_the_record_alone_triggers_a_pass(pg_conn, org_id, portfolio):
    vega, orion = portfolio
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    assert pr.run_pass(pg_conn, org_id, llm_client=model) == {"skipped": "unchanged"}
    pg_conn.execute("INSERT INTO tasks (project_id, title, owner, status) VALUES (%s, 'New task', 'Priya', 'not_started')", (vega,))
    assert "open" in pr.run_pass(pg_conn, org_id, llm_client=model)


def test_per_source_suggestions_leave_no_recheck_cards(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    mid = _message(pg_conn, org_id, "Specialist double-booked.", vega)
    create_state_change_proposal(pg_conn, org_id=org_id, project_id=vega, target_type="issue", field_name="create",
                                 proposed_value={"description": "x"}, rationale="x", inbox_message_id=mid,
                                 proposed_by="evidence_extraction")
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0


def test_reviewed_long_term_memory_is_member_scoped_background(pg_conn, org_id, member_id, portfolio, monkeypatch):
    vega, _ = portfolio
    _message(pg_conn, org_id, "Private cutover note.", vega, owner=member_id)
    calls = []

    def memory_context(conn, org, audience, now, *, report=None):
        calls.append(audience)
        return "Reviewed lesson: verify outcomes after date changes." if audience == member_id else ""

    monkeypatch.setattr(pr, "_reviewed_longitudinal_context", memory_context)
    org_model = Model(lambda t: [])
    member_model = Model(lambda t: [])

    pr.run_pass(pg_conn, org_id, llm_client=org_model)
    pr.run_pass(pg_conn, org_id, member_id, llm_client=member_model)

    assert "reviewed_long_term_memory" not in org_model.turns[0]
    assert member_model.turns[0]["reviewed_long_term_memory"].startswith("Reviewed lesson:")
    assert calls == [pr.ORG, pr.ORG, member_id, member_id]


def test_a_reviewed_memory_change_triggers_the_member_pass_without_new_source_text(
    pg_conn, org_id, member_id, portfolio, monkeypatch,
):
    vega, _ = portfolio
    _message(pg_conn, org_id, "Private staffing note.", vega, owner=member_id)
    current = {"text": "Reviewed lesson one."}
    monkeypatch.setattr(
        pr, "_reviewed_longitudinal_context",
        lambda conn, org, audience, now, **kwargs: current["text"] if audience == member_id else "",
    )
    model = Model(lambda t: [])

    pr.run_pass(pg_conn, org_id, member_id, llm_client=model)
    assert pr.run_pass(pg_conn, org_id, member_id, llm_client=model) == {"skipped": "unchanged"}

    current["text"] = "Reviewed lesson two."
    # A real review is a transactional dependency change, not an out-of-band mock mutation.
    pg_conn.execute("INSERT INTO longitudinal_personal_lesson_reviews(org_id,user_id,semantic_key,pattern_key,action,content) VALUES (%s,%s,'lesson',%s,'accepted',%s)",
                    (org_id, member_id, 'a' * 64, current['text']))
    assert "open" in pr.run_pass(pg_conn, org_id, member_id, llm_client=model)
    assert model.turns[-1]["reviewed_long_term_memory"] == "Reviewed lesson two."


# --- cost -----------------------------------------------------------------------------------------

def test_a_members_pass_reruns_for_their_own_sources_but_waits_on_org_wide_changes(pg_conn, org_id, member_id, portfolio):
    from datetime import datetime, timedelta, timezone
    vega, _ = portfolio
    _message(pg_conn, org_id, "Dana is out Oct 10-20.", vega, owner=member_id)
    model = Model(lambda t: [])
    t0 = datetime(2026, 10, 7, 9, tzinfo=timezone.utc)
    pr.run_pass(pg_conn, org_id, member_id, llm_client=model, now=t0)

    _message(pg_conn, org_id, "Org-wide: Orion standup notes.", vega)              # only shared material changed
    assert pr.run_pass(pg_conn, org_id, member_id, llm_client=model, now=t0 + timedelta(hours=1)) == {"skipped": "unchanged"}
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=t0 + timedelta(hours=1)) != {"skipped": "unchanged"}
    assert "open" in pr.run_pass(pg_conn, org_id, member_id, llm_client=model, now=t0 + timedelta(hours=7))

    _message(pg_conn, org_id, "Dana: back on Oct 15 after all.", vega, owner=member_id)   # their own changed
    assert "open" in pr.run_pass(pg_conn, org_id, member_id, llm_client=model, now=t0 + timedelta(hours=7, minutes=30))


def test_the_request_puts_what_was_seen_before_first_so_it_can_be_cached(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    sent = []

    class Recorder:
        def send(self, system, messages, tools):
            sent.append(messages[0]["content"])
            call = ToolCall(id="r", name="report_insights", input={"insights": []})
            return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[])

    pr.run_pass(pg_conn, org_id, llm_client=Recorder())
    _message(pg_conn, org_id, "Orion team: new ETA Oct 22.", vega)
    pr.run_pass(pg_conn, org_id, llm_client=Recorder())

    first, second = sent
    assert len(first) == 2 and "cache_control" in first[0]                 # nothing seen yet: record + new
    assert [b["text"] for b in second[:3]] == [first[0]["text"]] + [b["text"] for b in second[1:3]]
    seen = [json.loads(b["text"])["evidence_seen_before"]["label"] for b in second[1:-1]]
    new = [e["label"] for e in json.loads(second[-1]["text"])["evidence_new_since_last_pass"]]
    assert seen == ["E1", "E2"] and new == ["E3"] and "cache_control" in second[-2]


# --- long-term memory ---------------------------------------------------------------------------

def test_an_insight_whose_evidence_ages_out_of_the_window_is_remembered_not_rechecked(pg_conn, org_id, portfolio, monkeypatch):
    vega, _ = portfolio
    monkeypatch.setattr(pr, "MAX_MESSAGES", 3)                        # a tiny window: three newest sources
    risk = "Umber's vendor contract lapses Oct 31 unless renewed."
    old = _message(pg_conn, org_id, risk, vega)
    pg_conn.execute("UPDATE inbox_messages SET occurred_at = now() - interval '30 days' WHERE id = %s", (old,))
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [_insight("umber", _label(t, risk), headline="Umber contract may lapse")]))
    for i in range(16):                                                 # enough routine noise pushes it beyond the candidate window
        _message(pg_conn, org_id, f"Standup {i}: all on track.", vega)

    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0
    model = Model(lambda t: [{**_insight("umber", headline="Umber contract may lapse"), "evidence": []}])
    pr.run_pass(pg_conn, org_id, llm_client=model)

    [tracked] = model.turns[0]["insights_you_are_tracking"]
    assert tracked["key"] == "umber" and tracked["evidence"] == [] and tracked["earlier_evidence_not_shown"] == 1
    assert risk not in json.dumps(model.turns[0])                      # not re-sent: remembered
    row = pg_conn.execute("SELECT status, evidence_refs FROM portfolio_findings WHERE finding_type = %s",
                          (pr.FINDING_TYPE,)).fetchone()
    assert row["status"] == "open" and any(r.get("inbox_message_id") for r in row["evidence_refs"])
    owner = _owner(pg_conn, org_id)
    assert [i["headline"] for i in AttentionView(pg_conn, org_id, owner).queue(limit=10)] == ["Umber contract may lapse"]


def test_withdrawing_an_aged_out_source_still_makes_its_insight_a_recheck(pg_conn, org_id, portfolio, monkeypatch):
    vega, _ = portfolio
    secret = "Confidential: Verity's lead engineer resigns Nov 1."
    mid = _message(pg_conn, org_id, secret, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [_insight("verity", _label(t, secret), headline="Verity loses its lead")]))
    monkeypatch.setattr(pr, "MAX_MESSAGES", 2)
    for i in range(3):
        _message(pg_conn, org_id, f"Standup {i}.", vega)
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))

    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    assert model.turns[0]["insights_you_are_tracking"] == [] and "Verity" not in json.dumps(model.turns[0])
    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 1


# --- fact memory ----------------------------------------------------------------------------------

DEP = "Beacon's Dec 1 launch depends on the Meridian billing API, due Nov 15."
SLIP = "Meridian billing API is now expected Dec 10."


def _remember(key, *labels, kind="dependency", statement=DEP, projects=("Vega",)):
    return {"key": key, "kind": kind, "statement": statement, "projects": list(projects), "evidence": list(labels)}


def _facts_rows(conn, org):
    return [dict(r) for r in conn.execute("SELECT fact_key, status, retired_reason, evidence_refs FROM portfolio_facts "
                                          "WHERE org_id = %s ORDER BY first_noted_at, fact_key", (org,)).fetchall()]


def test_a_fact_outlives_its_evidence_and_an_insight_can_rest_on_it(pg_conn, org_id, portfolio, monkeypatch):
    vega, _ = portfolio
    owner = _owner(pg_conn, org_id)
    original = DEP + '\n' + 'Original evidence context. ' * 20
    dep = _message(pg_conn, org_id, original, vega)
    pg_conn.execute("UPDATE inbox_messages SET occurred_at = now() - interval '60 days' WHERE id = %s", (dep,))
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [_remember("beacon-needs-meridian", _label(t, original))]}))
    monkeypatch.setattr(pr, "MAX_MESSAGES", 2)
    # Historical retrieval now recovers this source. Keep this regression about
    # fact-only support by making the original source exceed the context budget.
    monkeypatch.setattr(pr, "MAX_EVIDENCE_CHARS", 250)
    for i in range(12):
        _message(pg_conn, org_id, f"Standup {i}.", vega)
    slip = _message(pg_conn, org_id, SLIP, vega)
    pg_conn.execute("UPDATE inbox_messages SET occurred_at = now() + interval '1 hour' WHERE id = %s", (slip,))

    def answer(turn):
        [fact] = turn["facts_you_remember"]
        assert fact["key"] == "beacon-needs-meridian" and fact["sources"][0].startswith("earlier source, ")
        assert DEP not in json.dumps(turn["evidence"])
        return [{**_insight("beacon-at-risk", _label(turn, SLIP), headline="Beacon launch at risk from Meridian slip"),
                 "facts": ["beacon-needs-meridian"]}]

    pr.run_pass(pg_conn, org_id, llm_client=Model(answer))

    [item] = AttentionView(pg_conn, org_id, owner).queue(limit=10)
    assert item["headline"] == "Beacon launch at risk from Meridian slip"
    cited = {str(r.get("inbox_message_id")) for r in item["evidence_refs"]}
    assert {dep, slip} <= cited and {"fact_key": "beacon-needs-meridian"} in item["evidence_refs"]


def test_a_fact_is_retired_when_its_source_is_withdrawn_and_never_shown_again(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    secret = "Confidential: Priya Nair also leads the Lyra cutover the week of Nov 17."
    mid = _message(pg_conn, org_id, secret, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("priya-lyra", _label(t, secret), kind="assignment", statement=secret)]}))
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    assert model.turns[0]["facts_you_remember"] == [] and "Priya" not in json.dumps(model.turns[0])
    assert model.turns[0]["facts_retired_since_last_pass"] == {"withdrawn": 1}
    assert _facts_rows(pg_conn, org_id)[0]["status"] == "retired"


def test_a_vanished_copy_drops_a_citation_and_no_source_left_retires_the_fact(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    a, b = _message(pg_conn, org_id, DEP, vega), _message(pg_conn, org_id, "Fwd: " + DEP, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("dep", _label(t, DEP), _label(t, "Fwd: " + DEP))]}))
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = %s", (b,))
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: []), force=True)
    [row] = _facts_rows(pg_conn, org_id)
    assert row["status"] == "active" and [r["inbox_message_id"] for r in row["evidence_refs"]] == [a]
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'superseded' WHERE id = %s", (a,))
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: []), force=True)
    assert _facts_rows(pg_conn, org_id)[0]["retired_reason"] == "source changed"


def test_facts_must_cite_evidence_and_can_be_updated_and_forgotten(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    _message(pg_conn, org_id, DEP, vega)
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("dep", _label(t, DEP)), _remember("made-up", "E99"), {"key": "x", "statement": "no evidence", "evidence": []}]}))
    assert (out["facts_added"], out["facts_dropped"]) == (1, 2)
    _message(pg_conn, org_id, SLIP, vega)
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("dep", _label(t, SLIP), statement="Beacon depends on the Meridian API, now due Dec 10.")]}))
    assert out["facts_updated"] == 1
    [row] = _facts_rows(pg_conn, org_id)
    assert len(row["evidence_refs"]) == 2                              # the new source added to the old one
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "forget": [{"key": "dep", "reason": "launch moved", "evidence": [_label(t, SLIP)]}]}),
                      force=True)
    assert out["facts_forgotten"] == 1 and _facts_rows(pg_conn, org_id)[0]["retired_reason"] == "forgotten: launch moved"


def test_a_members_facts_stay_in_their_own_pass(pg_conn, org_id, member_id, portfolio):
    vega, _ = portfolio
    private = "Dana is booked on the Vega cutover and the Lyra rehearsal on Nov 18."
    _message(pg_conn, org_id, private, vega, owner=member_id)
    out = pr.run_pass(pg_conn, org_id, member_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("dana", _label(t, private), kind="assignment", statement=private),
        _remember("orion", _label(t, ORION), kind="date", statement=ORION)]}))
    assert (out["facts_added"], out["facts_dropped"]) == (1, 1)        # the org-wide fact is the org pass's
    org_model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=org_model)
    assert org_model.turns[0]["facts_you_remember"] == [] and "Lyra rehearsal" not in json.dumps(org_model.turns[0])


def test_facts_behind_open_insights_keep_their_place_under_the_cap(pg_conn, org_id, portfolio, monkeypatch):
    vega, _ = portfolio
    facts = [f"Fact {i}: Vega milestone {i} is due Oct {i + 1}." for i in range(4)]
    for f in facts:
        _message(pg_conn, org_id, f, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        "insights": [{**_insight("watch", _label(t, ORION)), "facts": ["f0"]}],
        "remember": [_remember(f"f{i}", _label(t, f), kind="date", statement=f) for i, f in enumerate(facts)]}))
    monkeypatch.setattr(pr, "MAX_FACTS", 2)
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, force=True)
    shown = [f["key"] for f in model.turns[0]["facts_you_remember"]]
    assert "f0" in shown and len(shown) == 2 and model.turns[0]["facts_not_shown"] == 2


# --- citations are the privacy tether --------------------------------------------------------------

def test_an_insight_keeps_every_source_it_rested_on_so_a_later_withdrawal_still_hides_it(pg_conn, org_id, portfolio):
    """Citations aren't only provenance: they are what hides an insight when a source it came from is
    withdrawn later. However many passes re-cite newer evidence, the original source stays cited."""
    vega, _ = portfolio
    owner = _owner(pg_conn, org_id)
    secret = "Confidential: Vega's lead engineer resigns Nov 1."
    first = _message(pg_conn, org_id, secret, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [_insight("vega-staff", _label(t, secret), headline="Vega loses its lead")]))
    for i in range(15):                                  # many later passes cite only newer, routine mentions
        text = f"Vega standup {i}: hiring still open."
        _message(pg_conn, org_id, text, vega)
        pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t, text=text: [_insight("vega-staff", _label(t, text), headline="Vega loses its lead")]))
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (first,))
    assert [i["headline"] for i in AttentionView(pg_conn, org_id, owner).queue(limit=10)
            if i["kind"] == pr.FINDING_TYPE] == []


def test_fingerprint_separates_what_only_this_audience_reads_from_what_everyone_reads():
    from pmo_agents.portfolio_reasoning import _fingerprint
    inputs = {"tracked_view": [], "facts": [], "reviewed_memory": "", "claims": [],
              "context": {"longitudinal_memory": "", "deadline_review_date": None}}
    labels = {"E1": {"everyone": True}, "E2": {"everyone": False}}
    by_message = {"shared-msg": "E1", "private-msg": "E2"}
    base = _fingerprint(inputs, {"shared-msg": "a", "private-msg": "b"}, labels, by_message, {})
    private_edit = _fingerprint(inputs, {"shared-msg": "a", "private-msg": "B"}, labels, by_message, {})
    shared_edit = _fingerprint(inputs, {"shared-msg": "A", "private-msg": "b"}, labels, by_message, {})
    assert private_edit[0] != base[0] and private_edit[1] == base[1]
    assert shared_edit[0] == base[0] and shared_edit[1] != base[1]
    assert _fingerprint({**inputs, "claims": ["new"]}, {"shared-msg": "a", "private-msg": "b"},
                        labels, by_message, {})[1] != base[1]


def test_read_request_is_the_inverse_of_the_request_layout():
    from pmo_agents.portfolio_reasoning import _request, read_request
    long = "Beacon's launch depends on the Meridian billing API. " * 6
    seen = [{"label": "E1", "source": "email", "author": "a", "date": "2026-10-01", "projects": [], "text": long}]
    new = [{"label": "E2", "source": "slack", "author": "b", "date": "2026-10-02", "projects": [], "text": long}]
    stable = {"approved_state": {"decisions": ["SSO is out of scope"]}}
    volatile = {"as_of": "2026-10-02", "evidence_new_since_last_pass": new, "insights_you_are_tracking": []}
    back = read_request(_request(stable, seen, volatile))   # compacted: E2's text is sent as a reference
    assert back["stable"] == stable
    assert back["seen"] == seen
    assert back["volatile"]["evidence_new_since_last_pass"] == new
    assert back["volatile"]["as_of"] == "2026-10-02"


def test_a_passed_in_client_gets_the_reasoning_output_limit_and_caching():
    """The worker and the comparison adapter hand reasoning a usage meter around the default client
    (2,048 tokens, no caching). A long report cut off there is no report, so run_pass lifts both."""
    from pmo_agents.llm_client import CountingLLMClient, for_limits
    from pmo_agents.llm_router import default_client
    from pmo_agents.portfolio_reasoning import MAX_TOKENS
    meter = CountingLLMClient(default_client())
    lifted = for_limits(meter, MAX_TOKENS, cache=True)
    assert isinstance(lifted, CountingLLMClient) and lifted._shared is meter._shared  # same totals
    assert lifted._inner._max_tokens == MAX_TOKENS and lifted._inner._cache is True
    # never lowers a client's own larger limit
    assert for_limits(default_client(max_tokens=16000), MAX_TOKENS)._max_tokens == 16000
    # test fakes without the hook pass through unchanged
    fake = object()
    assert for_limits(fake, MAX_TOKENS) is fake


def test_a_fact_carrying_a_detail_from_an_uncited_source_goes_when_that_source_is_withdrawn(pg_conn, org_id, portfolio):
    """The live held-out run (2026-10-08): a fact cited only the public weekly update but carried the
    '~40k' backlog figure from a memo; after the memo was withdrawn the figure was still shown."""
    vega, _ = portfolio
    memo = "Legal memo: our contract with Vantor Labs ends 31 Oct. The labeling backlog (~40k images) has no replacement."
    weekly = "Weekly: labeling throughput 5k images/week. Training starts 16 Nov."
    memo_id = _message(pg_conn, org_id, memo, vega)
    _message(pg_conn, org_id, weekly, vega)
    leaky = "Labeling needs 8 weeks at 5k images/week for the ~40k backlog, but training starts 16 Nov."
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        "insights": [{**_insight("labels-late", _label(t, weekly), projects=["Vega"]), "headline": leaky}],
        "remember": [_remember("throughput", _label(t, weekly), kind="other", statement=leaky)]}))
    [fact] = _facts_rows(pg_conn, org_id)
    assert memo_id in [r["inbox_message_id"] for r in fact["evidence_refs"]]   # the memo counts as a source
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (memo_id,))
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    shown = json.dumps(model.turns[0])
    assert "40k" not in shown and "Vantor" not in shown              # neither the fact nor the insight
    assert _facts_rows(pg_conn, org_id)[0]["status"] == "retired"


def test_a_detail_common_to_many_sources_does_not_tie_a_fact_to_them(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    for i in range(3):
        _message(pg_conn, org_id, f"Note {i}: the Lumen release is on track.", vega)
    cited = "Lumen standup: build planned for Nov 3."
    _message(pg_conn, org_id, cited, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {"insights": [], "remember": [
        _remember("lumen", _label(t, cited), kind="date", statement="Lumen release build is planned for Nov 3, release on track.")]}))
    [fact] = _facts_rows(pg_conn, org_id)
    assert len(fact["evidence_refs"]) == 1          # 'release'/'track' are everywhere; nothing extra attached


def test_two_insights_on_one_withdrawn_source_leave_one_recheck_card(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    memo = "Memo: the Vega labeling vendor contract ends Oct 31."
    memo_id = _message(pg_conn, org_id, memo, vega)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [
        _insight("vendor-ends", _label(t, memo), projects=["Vega"]),
        {**_insight("no-renewal-owner", _label(t, memo), projects=["Vega"]), "headline": "Nobody owns the vendor renewal",
         "threatens": {"kind": "commitment", "what": "the labeling vendor renewal"},   # a different thing at risk
         "why": "The contract ends with no named owner.", "action": "Name an owner for the renewal."}]))
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (memo_id,))
    source_rechecks.refresh(pg_conn, org_id)
    cards = pg_conn.execute("SELECT evidence_refs FROM portfolio_findings WHERE org_id = %s AND finding_type = 'source_recheck' "
                            "AND status = 'open'", (org_id,)).fetchall()
    assert len(cards) == 1 and len(source_rechecks.insight_ids(cards[0]["evidence_refs"])) == 2


def test_ondatraces_own_open_checks_reach_the_pass_so_it_does_not_restate_them(pg_conn, org_id, member_id, portfolio):
    vega, _ = portfolio
    public = _message(pg_conn, org_id, "Finance: Vega forecast 1.56m against a 1.2m budget.", vega)
    private = _message(pg_conn, org_id, "Dana's note: Vega vendor invoice disputed.", vega, owner=member_id)
    for headline, mid in (("Budget estimate exceeds approved budget: Vega", public), ("Vendor invoice disputed: Vega", private)):
        pg_conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
                        "affected_project_ids, evidence_refs) VALUES (%s, 'contradiction', 'high', %s, 'x', %s::jsonb, %s::jsonb)",
                        (org_id, headline, json.dumps([vega]), json.dumps([{"inbox_message_id": mid}])))
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model)
    assert model.turns[0]["already_on_today"] == ["Budget estimate exceeds approved budget: Vega"]   # not Dana's
    assert "already_on_today" in pr.SYSTEM


def test_an_insight_that_names_nothing_at_risk_is_dropped(pg_conn, org_id, portfolio):
    vague = {**_insight("tagging"), "headline": "Evidence is tagged to four different projects"}
    vague.pop("threatens")
    unknown = {**_insight("odd"), "threatens": {"kind": "vibes", "what": "general unease"}}
    blank = {**_insight("blank"), "threatens": {"kind": "date", "what": " "}}
    model = Model(lambda t: [{**i, "evidence": [_label(t, ORION)]} for i in (vague, unknown, blank)]
                  + [_insight("orion-vega", _label(t, ORION))])
    out = pr.run_pass(pg_conn, org_id, llm_client=model)
    assert (out["open"], out["dropped"]) == (1, 3)
    [row] = pg_conn.execute("SELECT evidence_refs FROM portfolio_findings WHERE org_id = %s AND finding_type = %s",
                            (org_id, pr.FINDING_TYPE)).fetchall()
    assert {"kind": "date", "what": "the Vega launch"} in [r.get("threatens") for r in row["evidence_refs"]]
    # the model is shown it again next time, so it can keep it
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, force=True)
    assert model.turns[0]["insights_you_are_tracking"][0]["threatens"] == {"kind": "date", "what": "the Vega launch"}


def test_a_date_missing_from_the_approved_record_is_worth_watching_not_on_today(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    pg_conn.execute("UPDATE projects SET target_completion_date = '2026-10-15' WHERE id = %s", (vega,))
    dated = lambda t, key, due: {**_insight(key, _label(t, VEGA), _label(t, ORION), projects=["Vega"], headline=key),
                                 "why": key, "threatens": {"kind": "date", "what": key, "due": due, "expected": "2026-11-10"}}
    model = Model(lambda t: [dated(t, "matches the record", "2026-10-15"), dated(t, "not in the record", "2026-11-01")])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["held_back"] == {"date_not_in_record": 1}
    severity = {r["headline"]: r["severity"] for r in pg_conn.execute(
        "SELECT headline, severity FROM portfolio_findings WHERE org_id = %s AND finding_type = %s AND status = 'open'",
        (org_id, pr.FINDING_TYPE)).fetchall()}
    assert severity == {"matches the record": "high", "not in the record": "low"}


def test_a_concern_that_is_only_exposed_is_held_back_whatever_its_kind(pg_conn, org_id, portfolio):
    """Nothing broken yet: a client's question, or less margin than before. A slip labelled a dependency
    with days in hand is checked like a date."""
    said = lambda t, key, threatens: {**_insight(key, _label(t, VEGA), _label(t, ORION), projects=["Vega"], headline=key),
                                      "why": key, "threatens": {"what": key, **threatens}}
    model = Model(lambda t: [
        said(t, "client asked, nobody agreed", {"kind": "scope", "status": "exposed"}),
        said(t, "promised outside scope", {"kind": "scope", "status": "broken"}),
        said(t, "will miss the date", {"kind": "date", "status": "will_break"}),
        said(t, "delivery lands before it is needed", {"kind": "dependency", "status": "will_break",
                                                       "due": "2026-11-09", "expected": "2026-11-04"}),
        said(t, "no status given", {"kind": "budget"}),
        said(t, "promise dated after the estimate", {"kind": "scope", "status": "broken", "due": "2026-11-09", "expected": "2026-11-04"}),
        # A real overrun the model called exposed: its own dates say expected is after due, so it is kept.
        said(t, "overrun labelled exposed", {"kind": "date", "status": "exposed", "due": "2026-11-04", "expected": "2026-11-09"})])

    result = pr.run_pass(pg_conn, org_id, llm_client=model)

    assert result["held_back"] == {"nothing_broken_yet": 1, "date_not_at_risk": 1}
    assert sorted(r["headline"] for r in _open(pg_conn, org_id)) == [
        "no status given", "overrun labelled exposed", "promise dated after the estimate", "promised outside scope",
        "will miss the date"]


def test_an_insight_reworded_on_a_fact_corrected_in_the_same_pass_replaces_the_old_wording(pg_conn, org_id, portfolio):
    """Seen in the 2026-11-14 live run: the PM parked a request, then promised it. The pass forgot the 'parked'
    fact and re-reported the insight still naming it; the update was dropped and Today kept the old wording."""
    vega, _ = portfolio
    parked = "Invoice payment is parked for phase 2."
    _message(pg_conn, org_id, parked, vega)
    first = Model(lambda t: {"insights": [{**_insight("invoice", _label(t, parked), projects=["Vega"], headline="Request parked"),
                                           "facts": ["parked"], "concern_fact": "parked"}],
                             "remember": [_remember("parked", _label(t, parked), kind="commitment", statement=parked)]})
    assert pr.run_pass(pg_conn, org_id, llm_client=first)["open"] == 1
    promised = "Call notes: the PM promised invoice payment in the first release."
    _message(pg_conn, org_id, promised, vega)
    second = Model(lambda t: {
        "insights": [{**_insight("invoice", _label(t, promised), projects=["Vega"], headline="PM promised it"),
                      "facts": ["parked", "promise"], "concern_fact": "parked"}],
        "remember": [_remember("promise", _label(t, promised), kind="commitment", statement=promised)],
        "forget": [{"key": "parked", "reason": "promised instead", "evidence": [_label(t, promised)]}]})

    result = pr.run_pass(pg_conn, org_id, llm_client=second)

    assert result["facts_forgotten"] == 1 and result["held_back"] == {}
    assert [r["headline"] for r in _open(pg_conn, org_id)] == ["PM promised it"]
