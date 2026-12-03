"""The same event reported twice -- a retried sync, a forwarded email -- makes one suggestion, not two,
without letting someone's personal source hold back a suggestion the rest of the org could see."""

import pytest

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.project_evidence import propose_from_project_evidence
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project

EVENT = "Orion handoff slipped three days; this blocks Vega testing."


@pytest.fixture()
def org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    return org_id


def _evidence(conn, org, project, body, owner=None):
    mid = str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'email', 'Dana', %s, %s, %s) RETURNING id", (org, body, owner is not None, owner),
    ).fetchone()["id"])
    conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (project, mid))
    return mid


def _flag(tool, description, excerpt=EVENT):
    return FakeLLMClient([
        tool_call_result([("c1", tool, {"description": description, "severity": "high", "excerpt": excerpt})]),
        text_result("Done."),
    ])


def _waiting(conn, project):
    return conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE project_id = %s AND status = 'open'",
                        (project,)).fetchone()["n"]


def test_a_replayed_event_makes_one_suggestion(pg_conn, org):
    project = seed_project(pg_conn, org, "Vega")
    _evidence(pg_conn, org, project, EVENT)
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag("flag_issue", "Orion handoff slipped by three days, blocking Vega testing."))
    _evidence(pg_conn, org, project, EVENT)  # the retried copy
    second = _flag("flag_issue", "The Orion handoff slipped three days and is blocking Vega testing.")

    result = propose_from_project_evidence(pg_conn, org, project, llm_client=second)

    assert result["proposals"] == 0 and _waiting(pg_conn, project) == 1
    # the model was shown what is already waiting, and told why the repeat was skipped
    assert "Waiting for review: issue: Orion handoff slipped by three days" in second.sent_messages_log[0][0]["content"]
    assert "already waiting for review" in str(second.sent_messages_log[-1])


def test_a_risk_and_an_issue_saying_the_same_thing_are_one_suggestion(pg_conn, org):
    project = seed_project(pg_conn, org, "Vega")
    _evidence(pg_conn, org, project, EVENT)
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag("flag_risk", "Vega testing may slip: the Orion handoff slipped."))
    _evidence(pg_conn, org, project, "Fwd: " + EVENT)
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag("flag_issue", "Orion handoff slipped; Vega testing is blocked."))
    assert _waiting(pg_conn, project) == 1  # same quote, similar wording


def test_different_issues_are_both_kept(pg_conn, org):
    project = seed_project(pg_conn, org, "Vega")
    _evidence(pg_conn, org, project, EVENT + " Separately, the vendor contract lapses Nov 1.")
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag("flag_issue", "Orion handoff slipped, blocking Vega testing."))
    _evidence(pg_conn, org, project, "The vendor contract lapses Nov 1.")
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag(
        "flag_risk", "Vendor contract lapses Nov 1 with no renewal in sight.", excerpt="The vendor contract lapses Nov 1."))
    assert _waiting(pg_conn, project) == 2


def test_a_personal_sources_suggestion_does_not_hold_back_a_shared_one(pg_conn, org, member_id):
    project = seed_project(pg_conn, org, "Vega")
    _evidence(pg_conn, org, project, EVENT, owner=member_id)
    propose_from_project_evidence(pg_conn, org, project, llm_client=_flag("flag_issue", "Orion handoff slipped, blocking Vega testing."),
                                  viewer_user_id=member_id)
    _evidence(pg_conn, org, project, EVENT)  # the same news, from a shared channel
    shared = _flag("flag_issue", "Orion handoff slipped, blocking Vega testing.")

    propose_from_project_evidence(pg_conn, org, project, llm_client=shared)

    assert _waiting(pg_conn, project) == 2
    assert "Waiting for review: none" in shared.sent_messages_log[0][0]["content"]  # the private one isn't shown


def test_tasks_match_only_on_the_same_title(pg_conn, org):
    project = seed_project(pg_conn, org, "Vega")
    _evidence(pg_conn, org, project, "We still need to deliver the API and deliver the UI.")
    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "propose_task", {"title": "Deliver API", "rationale": "Needed.", "excerpt": "deliver the API"}),
            ("c2", "propose_task", {"title": "Deliver UI", "rationale": "Needed.", "excerpt": "deliver the UI"}),
            ("c3", "propose_task", {"title": "deliver api", "rationale": "Needed.", "excerpt": "deliver the API"}),
        ]),
        text_result("Done."),
    ])
    propose_from_project_evidence(pg_conn, org, project, llm_client=llm)
    assert _waiting(pg_conn, project) == 2
