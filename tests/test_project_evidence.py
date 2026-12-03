"""The source signals a project was discovered from become reviewable proposals, each pinned to the
message it quotes; discovered work linked to an existing project brings its evidence along."""

import pytest

from pmo_agents.entitlements import EntitlementError, grant_entitlement
from pmo_agents.project_evidence import fetch_unextracted_evidence, propose_from_project_evidence
from pmo_agents.state_change_proposals import describe_proposal
from pmo_agents.workspace_discovery import link_candidate_to_project
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project

EMAIL = ("Quick heads-up on the billing cutover: the vendor still hasn't sent the new billing schema. "
         "If we don't have it by Oct 10 we can't hit the Nov 1 go-live.")
CHAT = "ledger move standup: data mapping is done. I'll send finance the revised migration plan Friday."


@pytest.fixture()
def org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    return org_id


def _signal(conn, org_id, source, author, body):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, %s, %s, %s) RETURNING id",
        (org_id, source, author, body),
    ).fetchone()["id"])


def _link(conn, project_id, message_id):
    conn.execute(
        "INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (project_id, message_id),
    )


@pytest.fixture()
def ledger(pg_conn, org):
    project_id = seed_project(pg_conn, org, "Ledger Move")
    email = _signal(pg_conn, org, "email", "Dana Reyes", EMAIL)
    chat = _signal(pg_conn, org, "chat", "Priya Shah", CHAT)
    _link(pg_conn, project_id, email)
    _link(pg_conn, project_id, chat)
    return project_id, email, chat


def _proposals(conn, project_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM state_change_proposals WHERE project_id = %s ORDER BY created_at", (project_id,),
    ).fetchall()]


def test_signals_become_proposals_each_pinned_to_the_message_it_quotes(pg_conn, org, ledger):
    project_id, email, chat = ledger
    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "flag_risk", {
                "description": "Nov 1 go-live at risk: vendor billing schema not delivered.", "severity": "high",
                "excerpt": "If we don't have it by Oct 10 we can't hit the Nov 1 go-live.",
            }),
            ("c2", "propose_task", {
                "title": "Send finance the revised migration plan", "owner": "Priya Shah",
                "rationale": "Priya committed to it.", "excerpt": "I'll send finance the revised migration plan Friday.",
            }),
        ]),
        text_result("Done."),
    ])

    result = propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)

    assert result == {"messages_read": 2, "proposals": 2}
    proposals = _proposals(pg_conn, project_id)
    assert len(proposals) == 2
    by_type = {p["target_type"]: p for p in proposals}
    risk, task = by_type["risk"], by_type["task"]
    assert (risk["target_type"], str(risk["inbox_message_id"])) == ("risk", email)
    assert (task["target_type"], str(task["inbox_message_id"])) == ("task", chat)
    assert risk["evidence_refs"][0] == {
        "type": "source_signal", "inbox_message_id": email, "source": "email", "author": "Dana Reyes",
        "excerpt": "If we don't have it by Oct 10 we can't hit the Nov 1 go-live.",
    }
    assert risk["proposed_value"]["category"] == "reported"
    assert all(p["proposed_by"] == "evidence_extraction" and p["status"] == "open" for p in (risk, task))
    # Both messages are now marked read, and the model saw both with who sent them.
    assert fetch_unextracted_evidence(pg_conn, project_id) == []
    prompt = llm.sent_messages_log[0][0]["content"]
    assert "[email from Dana Reyes" in prompt and "[chat from Priya Shah" in prompt


def test_a_quote_spanning_two_messages_is_rejected(pg_conn, org, ledger):
    project_id, _, _ = ledger
    spanning = "go-live. ledger move standup"
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {"description": "x", "severity": "low", "excerpt": spanning})]),
        text_result("Done."),
    ])

    propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)

    assert _proposals(pg_conn, project_id) == []
    assert "not found verbatim" in str(llm.sent_messages_log[-1])


def test_a_second_run_reads_only_new_signals_and_a_run_with_none_makes_no_llm_call(pg_conn, org, ledger):
    project_id, _, _ = ledger
    propose_from_project_evidence(pg_conn, org, project_id, llm_client=FakeLLMClient([text_result("Nothing.")]))

    assert propose_from_project_evidence(pg_conn, org, project_id, llm_client=FakeLLMClient([])) == {
        "messages_read": 0, "proposals": 0,
    }

    late = _signal(pg_conn, org, "chat", "Sam", "ledger move: load test env still not provisioned")
    _link(pg_conn, project_id, late)
    llm = FakeLLMClient([text_result("Nothing.")])
    assert propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)["messages_read"] == 1
    assert "load test env" in llm.sent_messages_log[0][0]["content"]
    assert EMAIL not in llm.sent_messages_log[0][0]["content"]


def test_a_failed_model_call_writes_nothing_and_leaves_the_signals_unread(pg_conn, org, ledger):
    project_id, _, _ = ledger
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Go-live at risk", "severity": "high", "excerpt": "we can't hit the Nov 1 go-live",
        })]),
        # nothing scripted for the follow-up: the fake raises, like an API outage
    ])

    with pytest.raises(AssertionError):
        propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)

    assert _proposals(pg_conn, project_id) == []
    assert len(fetch_unextracted_evidence(pg_conn, project_id)) == 2


def test_another_orgs_project_is_refused(pg_conn, org, ledger):
    project_id, _, _ = ledger
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    grant_entitlement(pg_conn, other, "project_signals")

    with pytest.raises(ValueError):
        propose_from_project_evidence(pg_conn, other, project_id, llm_client=FakeLLMClient([]))


def test_it_requires_the_entitlement(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Ledger Move")
    with pytest.raises(EntitlementError):
        propose_from_project_evidence(pg_conn, org_id, project_id, llm_client=FakeLLMClient([]))


def test_linking_discovered_work_to_an_existing_project_brings_its_evidence(pg_conn, org):
    project_id = seed_project(pg_conn, org, "Ledger Move")
    message_id = _signal(pg_conn, org, "email", "Dana", EMAIL)
    candidate_id = str(pg_conn.execute(
        "INSERT INTO discovered_work (org_id, working_name) VALUES (%s, 'Billing Migration') RETURNING id", (org,),
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO discovered_work_evidence (discovered_work_id, inbox_message_id, match_reason) VALUES (%s, %s, 'test')",
        (candidate_id, message_id),
    )

    link_candidate_to_project(pg_conn, org, candidate_id, project_id, "pat@x.com")

    assert [str(m["inbox_message_id"]) for m in fetch_unextracted_evidence(pg_conn, project_id)] == [message_id]


@pytest.mark.parametrize("proposal, headline, detail", [
    ({"target_type": "task", "field_name": "create", "proposed_value": {"title": "Send plan", "owner": "Priya", "due_date": "2026-10-02"}},
     "New task: Send plan", "owner Priya, due 2026-10-02"),
    ({"target_type": "risk", "field_name": "create", "proposed_value": {"description": "Vendor late", "severity": "high"}},
     "New risk (high): Vendor late", None),
    ({"target_type": "task", "field_name": "status", "target_title": "Data mapping",
      "current_value": "in_progress", "proposed_value": "done"},
     "Change 'Data mapping' status: in progress → done", None),
    ({"target_type": "milestone", "field_name": "target_date", "proposed_value": "2026-12-01"},
     "Set the milestone target date to Dec 1, 2026", None),
    ({"target_type": "project", "field_name": "target_completion_date", "project_name": "Customer Launch",
      "current_value": "2026-10-13", "proposed_value": "2026-10-20"},
     "Change Customer Launch target date: Oct 13, 2026 → Oct 20, 2026", None),
])
def test_proposals_are_described_in_plain_language(proposal, headline, detail):
    assert describe_proposal(proposal) == {"headline": headline, "detail": detail}


def test_finished_work_is_proposed_as_a_done_task_and_accepting_records_it_done(pg_conn, org, ledger):
    from pmo_agents.state_change_execution import accept_state_change_proposal

    project_id, _, _ = ledger
    llm = FakeLLMClient([
        tool_call_result([("c1", "propose_task", {
            "title": "Data mapping", "status": "done", "rationale": "Priya said it is done.",
            "excerpt": "data mapping is done",
        })]),
        text_result("Done."),
    ])
    propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)
    (proposal,) = _proposals(pg_conn, project_id)
    assert describe_proposal(proposal)["headline"] == "New task (already done): Data mapping"

    result = accept_state_change_proposal(pg_conn, org, str(proposal["id"]), reviewed_by="pat")

    status = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (result["task_id"],)).fetchone()["status"]
    assert status == "done"


def test_a_new_task_with_an_unknown_status_is_rejected(pg_conn, org, ledger):
    project_id, _, _ = ledger
    llm = FakeLLMClient([
        tool_call_result([("c1", "propose_task", {
            "title": "Data mapping", "status": "completed", "rationale": "x", "excerpt": "data mapping is done",
        })]),
        text_result("Done."),
    ])
    propose_from_project_evidence(pg_conn, org, project_id, llm_client=llm)
    assert _proposals(pg_conn, project_id) == []




def test_viewer_scoped_evidence_read_leaves_other_members_private_source_unread(
    pg_conn, org, member_id,
):
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (member_id, org),
    )
    other = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('other-evidence-owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (other, org),
    )
    project_id = seed_project(pg_conn, org, "Private Evidence Project")

    own_message = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, body, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'My private launch evidence.', true, %s)
           RETURNING id""",
        (org, member_id),
    ).fetchone()["id"])
    other_message = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, body, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'Another member private evidence.', true, %s)
           RETURNING id""",
        (org, other),
    ).fetchone()["id"])
    _link(pg_conn, project_id, own_message)
    _link(pg_conn, project_id, other_message)

    visible = fetch_unextracted_evidence(
        pg_conn, project_id, org_id=org, viewer_user_id=member_id
    )
    assert [str(row["inbox_message_id"]) for row in visible] == [own_message]

    llm = FakeLLMClient([text_result("Nothing to propose.")])
    result = propose_from_project_evidence(
        pg_conn, org, project_id, llm_client=llm, viewer_user_id=member_id
    )
    assert result == {"messages_read": 1, "proposals": 0}
    prompt = llm.sent_messages_log[0][0]["content"]
    assert "My private launch evidence." in prompt
    assert "Another member private evidence." not in prompt

    states = {
        str(row["inbox_message_id"]): row["extracted_at"]
        for row in pg_conn.execute(
            "SELECT inbox_message_id, extracted_at FROM project_evidence_links WHERE project_id = %s",
            (project_id,),
        ).fetchall()
    }
    assert states[own_message] is not None
    assert states[other_message] is None
