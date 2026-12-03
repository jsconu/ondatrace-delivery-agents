"""Meeting Agent end to end against a real DB with a scripted LLM (FakeLLMClient raises if asked for a
response it was not scripted with, so a missing/extra LLM call fails the test -- that is how the
"no attribution call when attendees settle it" cases prove themselves). Everything the agent proposes
lands in state_change_proposals (ADR-0004) and changes nothing until accepted."""

import psycopg
import pytest
from psycopg.types.json import Jsonb

from pmo_agents.entitlements import EntitlementError, grant_entitlement
from pmo_agents.meeting_agent import tools
from pmo_agents.meeting_agent.agent import process_meetings
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_task

TRANSCRIPT = (
    "Dana: The vendor hasn't delivered the billing schema, so we're going to miss the March cutover.\n"
    "Priya: I'll send the revised migration plan to finance by Friday.\n"
    "Dana: Also the data-mapping task is finished, we can close that out.\n"
    "Sam: Honestly I'm worried the load test environment won't be ready in time."
)
EMPTY = {"processed": 0, "needs_attribution": 0, "proposals": 0, "errors": {}}


@pytest.fixture()
def entitled_org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    tools.set_meeting_analysis_enabled(pg_conn, org_id, True)
    return org_id


@pytest.fixture()
def atlas(pg_conn, entitled_org):
    project_id = seed_project(pg_conn, entitled_org, "Atlas Billing Migration")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, %s, %s)",
        (project_id, "Dana Reyes", Jsonb({"email": "dana@acme.com"})),
    )
    return project_id


def _stage(conn, org_id, title="Atlas weekly sync", attendees=None, transcript=TRANSCRIPT, external_id="m-1"):
    return tools.stage_meeting(
        conn, org_id, "teams", title, transcript, external_id=external_id,
        attendees=attendees if attendees is not None else [{"name": "Dana Reyes", "email": "dana@acme.com"}],
    )


def _meeting(conn, meeting_id):
    return conn.execute("SELECT * FROM meeting_records WHERE id = %s", (meeting_id,)).fetchone()


def _proposals(conn, org_id, meeting_id):
    return tools.fetch_meeting_proposals(conn, org_id, str(meeting_id))


def test_attendees_settle_attribution_with_no_attribution_llm_call_and_transcript_is_discarded(
    pg_conn, entitled_org, atlas,
):
    task_id = seed_task(pg_conn, atlas, "Data mapping", status="in_progress")
    meeting_id = _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "flag_issue", {
                "description": "Vendor has not delivered the billing schema; March cutover will be missed.",
                "severity": "high",
                "excerpt": "The vendor hasn't delivered the billing schema, so we're going to miss the March cutover.",
            }),
            ("c2", "flag_risk", {
                "description": "Load test environment may not be ready in time.", "severity": "medium",
                "excerpt": "I'm worried the load test environment won't be ready in time.",
            }),
            ("c3", "propose_task", {
                "title": "Send revised migration plan to finance", "owner": "Priya", "due_date": "2026-10-02",
                "rationale": "Priya committed to it.",
                "excerpt": "I'll send the revised migration plan to finance by Friday.",
            }),
            ("c4", "suggest_task_update", {
                "task_id": task_id, "field": "status", "new_value": "done",
                "rationale": "Dana said the data-mapping task is finished.",
                "excerpt": "the data-mapping task is finished, we can close that out.",
            }),
        ]),
        text_result("Done."),
    ])

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result == {"processed": 1, "needs_attribution": 0, "proposals": 4, "errors": {}}
    meeting = _meeting(pg_conn, meeting_id)
    assert meeting["status"] == "processed" and meeting["transcript_text"] is None
    assert meeting["proposals_created"] == 4
    assert (str(meeting["project_id"]), meeting["attribution_method"]) == (atlas, "attendees")
    proposals = _proposals(pg_conn, entitled_org, meeting_id)
    assert sorted((p["target_type"], p["field_name"]) for p in proposals) == [
        ("issue", "create"), ("risk", "create"), ("task", "create"), ("task", "status"),
    ]
    assert all(p["status"] == "open" and p["proposed_by"] == "meeting_agent" for p in proposals)
    assert all(str(p["project_id"]) == atlas for p in proposals)
    assert all(p["evidence_refs"][0]["excerpt"] and p["evidence_refs"][0]["meeting_title"] == "Atlas weekly sync"
               for p in proposals)
    task_change = next(p for p in proposals if p["field_name"] == "status")
    assert (str(task_change["target_id"]), task_change["current_value"], task_change["proposed_value"]) == (
        task_id, "in_progress", "done",
    )


def test_a_task_change_from_a_meeting_never_applies_itself_even_on_an_autonomous_project(pg_conn, entitled_org, atlas):
    """Projects default to autonomous, where task_update_agent applies a change outright. A transcript is
    external evidence, so the meeting agent only ever proposes (action_policy VERIFIED_STATE_CHANGE)."""
    task_id = seed_task(pg_conn, atlas, "Data mapping", status="in_progress")
    _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([("c1", "suggest_task_update", {
            "task_id": task_id, "field": "status", "new_value": "done", "rationale": "Finished.",
            "excerpt": "the data-mapping task is finished",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "in_progress"
    assert pg_conn.execute("SELECT count(*) AS n FROM task_update_log").fetchone()["n"] == 0


def test_a_task_change_carries_the_milestones_it_sits_upstream_of(pg_conn, entitled_org, atlas):
    milestone_id = pg_conn.execute(
        "INSERT INTO project_milestones (project_id, name) VALUES (%s, 'Cutover') RETURNING id", (atlas,),
    ).fetchone()["id"]
    item_id = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, linked_milestone_id) VALUES (%s, 'Cutover work', %s) RETURNING id",
        (atlas, milestone_id),
    ).fetchone()["id"]
    upstream = seed_task(pg_conn, atlas, "Data mapping", status="in_progress")
    downstream = seed_task(pg_conn, atlas, "Cutover rehearsal")
    pg_conn.execute("UPDATE tasks SET backlog_item_id = %s WHERE id = %s", (item_id, downstream))
    pg_conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)", (downstream, upstream))
    meeting_id = _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([("c1", "suggest_task_update", {
            "task_id": upstream, "field": "status", "new_value": "done", "rationale": "Finished.",
            "excerpt": "the data-mapping task is finished",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    (proposal,) = _proposals(pg_conn, entitled_org, meeting_id)
    assert proposal["impact_time"] == {"upstream_milestones": ["Cutover"]}


def test_duplicate_or_no_op_task_changes_are_skipped(pg_conn, entitled_org, atlas):
    task_id = seed_task(pg_conn, atlas, "Data mapping", status="in_progress")
    meeting_id = _stage(pg_conn, entitled_org)
    change = {"task_id": task_id, "field": "status", "new_value": "done", "rationale": "Finished.",
              "excerpt": "the data-mapping task is finished"}
    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "suggest_task_update", change),
            ("c2", "suggest_task_update", change),
            ("c3", "suggest_task_update", {**change, "new_value": "in_progress"}),
        ]),
        text_result("Done."),
    ])

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["proposals"] == 1 and len(_proposals(pg_conn, entitled_org, meeting_id)) == 1


def test_an_excerpt_that_is_not_in_the_transcript_is_rejected_and_the_model_can_retry(pg_conn, entitled_org, atlas):
    meeting_id = _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Invented.", "severity": "high", "excerpt": "We will definitely lose the client.",
        })]),
        tool_call_result([("c2", "flag_risk", {
            "description": "Load test environment may not be ready.", "severity": "medium",
            "excerpt": "worried the load test environment won't be ready in time",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    proposals = _proposals(pg_conn, entitled_org, meeting_id)
    assert len(proposals) == 1 and "Load test" in proposals[0]["proposed_value"]["description"]
    # The fake logs the same (growing) message list each call, so the whole conversation is in the last entry.
    assert "not found verbatim" in str(llm.sent_messages_log[-1])


@pytest.mark.parametrize("severity", ["catastrophic", "critical"])
def test_a_severity_outside_the_models_range_is_rejected(pg_conn, entitled_org, atlas, severity):
    """critical is a person's call to escalate to, not the model's."""
    meeting_id = _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "x", "severity": severity, "excerpt": "worried the load test environment",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert _proposals(pg_conn, entitled_org, meeting_id) == []


def test_both_prompts_carry_the_shared_agent_contract(pg_conn, entitled_org, atlas):
    from pmo_agents.agent_contract import UNIVERSAL_AGENT_CONTRACT

    beacon = seed_project(pg_conn, entitled_org, "Beacon Mobile Launch")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, %s, %s)",
        (beacon, "Dana Reyes", Jsonb({"email": "dana@acme.com"})),
    )
    _stage(pg_conn, entitled_org, title="Sync")
    llm = FakeLLMClient([
        tool_call_result([("a1", "select_project", {"project_id": atlas, "confidence": "high", "reason": "billing"})]),
        text_result("Nothing to propose."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert len(llm.system_log) == 2 and all(s.startswith(UNIVERSAL_AGENT_CONTRACT) for s in llm.system_log)


def test_an_ambiguous_meeting_is_placed_by_the_llm_when_it_is_confident(pg_conn, entitled_org, atlas):
    beacon = seed_project(pg_conn, entitled_org, "Beacon Mobile Launch")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, %s, %s)",
        (beacon, "Dana Reyes", Jsonb({"email": "dana@acme.com"})),
    )
    meeting_id = _stage(pg_conn, entitled_org, title="Sync")
    llm = FakeLLMClient([
        tool_call_result([("a1", "select_project", {
            "project_id": atlas, "confidence": "high", "reason": "They discuss the billing schema cutover.",
        })]),
        text_result("Nothing to propose."),
    ])

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["processed"] == 1
    meeting = _meeting(pg_conn, meeting_id)
    assert (str(meeting["project_id"]), meeting["attribution_method"]) == (atlas, "llm")


def test_a_confirmed_alias_settles_a_tie_the_project_name_alone_would_not(pg_conn, entitled_org, atlas):
    """Attendees overlap both projects; the meeting uses the team's own name for Atlas ("Ledger Move"),
    which only project_aliases knows about."""
    beacon = seed_project(pg_conn, entitled_org, "Beacon Mobile Launch")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, %s, %s)",
        (beacon, "Dana Reyes", Jsonb({"email": "dana@acme.com"})),
    )
    pg_conn.execute(
        "INSERT INTO project_aliases (org_id, project_id, alias, normalized_alias) VALUES (%s, %s, %s, %s)",
        (entitled_org, atlas, "Ledger Move", "ledger move"),
    )
    meeting_id = _stage(pg_conn, entitled_org, title="Ledger Move standup")

    result = process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([text_result("Nothing.")]))

    assert result["processed"] == 1
    meeting = _meeting(pg_conn, meeting_id)
    assert (str(meeting["project_id"]), meeting["attribution_method"]) == (atlas, "title")


@pytest.mark.parametrize("answer", [
    {"project_id": None, "confidence": "low", "reason": "unclear"},
    {"project_id": "00000000-0000-0000-0000-000000000000", "confidence": "high", "reason": "not a candidate"},
])
def test_an_unconfident_or_invalid_llm_answer_leaves_the_meeting_for_a_human_with_its_transcript_held(
    pg_conn, entitled_org, atlas, answer,
):
    beacon = seed_project(pg_conn, entitled_org, "Beacon Mobile Launch")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, %s, %s)",
        (beacon, "Dana Reyes", Jsonb({"email": "dana@acme.com"})),
    )
    meeting_id = _stage(pg_conn, entitled_org, title="Sync")
    llm = FakeLLMClient([tool_call_result([("a1", "select_project", answer)])])

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["needs_attribution"] == 1 and result["proposals"] == 0
    meeting = _meeting(pg_conn, meeting_id)
    assert meeting["status"] == "needs_attribution" and meeting["project_id"] is None
    assert meeting["transcript_text"] == TRANSCRIPT  # held only until a human decides
    assert [m["id"] for m in tools.fetch_meetings_needing_attribution(pg_conn, entitled_org)] == [meeting["id"]]


def test_no_overlap_with_any_project_goes_to_a_human_without_an_llm_call(pg_conn, entitled_org, atlas):
    _stage(pg_conn, entitled_org, title="Lunch", attendees=[{"name": "Stranger Danger", "email": "s@x.com"}])

    result = process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))

    assert result["needs_attribution"] == 1 and result["errors"] == {}


def test_a_human_attribution_requeues_the_meeting_and_the_next_run_extracts_against_that_project(
    pg_conn, entitled_org, atlas,
):
    meeting_id = _stage(pg_conn, entitled_org, title="Lunch", attendees=[])
    process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))
    assert _meeting(pg_conn, meeting_id)["status"] == "needs_attribution"

    assert tools.attribute_meeting_by_human(pg_conn, entitled_org, meeting_id, atlas, "pat@x.com") == {"attributed": True}
    llm = FakeLLMClient([text_result("Nothing to propose.")])
    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["processed"] == 1
    meeting = _meeting(pg_conn, meeting_id)
    assert (meeting["attribution_method"], meeting["transcript_text"]) == ("human", None)


def test_a_human_cannot_attribute_a_meeting_to_another_orgs_project(pg_conn, entitled_org, atlas):
    other_org = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"]
    foreign_project = seed_project(pg_conn, str(other_org), "Foreign")
    meeting_id = _stage(pg_conn, entitled_org, title="Lunch", attendees=[])
    process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))

    result = tools.attribute_meeting_by_human(pg_conn, entitled_org, meeting_id, foreign_project, "pat@x.com")

    assert result["attributed"] is False
    assert _meeting(pg_conn, meeting_id)["status"] == "needs_attribution"


def test_a_failure_partway_through_leaves_no_half_written_proposals_and_counts_an_attempt(
    pg_conn, entitled_org, atlas,
):
    meeting_id = _stage(pg_conn, entitled_org)
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Load test environment may not be ready.", "severity": "medium",
            "excerpt": "worried the load test environment won't be ready in time",
        })]),
        # Nothing scripted for the follow-up call: the fake raises, simulating an API failure.
    ])

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["processed"] == 0 and list(result["errors"]) == [str(meeting_id)]
    assert _proposals(pg_conn, entitled_org, meeting_id) == []
    meeting = _meeting(pg_conn, meeting_id)
    assert (meeting["status"], meeting["process_attempts"]) == ("queued", 1)
    assert meeting["transcript_text"] == TRANSCRIPT


def test_a_meeting_that_keeps_failing_stops_being_retried(pg_conn, entitled_org, atlas):
    meeting_id = _stage(pg_conn, entitled_org)
    pg_conn.execute("UPDATE meeting_records SET process_attempts = %s", (tools.MAX_PROCESS_ATTEMPTS,))

    result = process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))

    assert result == EMPTY
    assert _meeting(pg_conn, meeting_id)["status"] == "queued"


def test_a_long_transcript_is_read_in_several_passes_and_quotes_from_any_pass_are_accepted(
    pg_conn, entitled_org, atlas, monkeypatch,
):
    monkeypatch.setattr("pmo_agents.evidence_extraction.agent.CHUNK_CHARS", 120)
    _stage(pg_conn, entitled_org)
    from pmo_agents.evidence_extraction.agent import chunk_text as chunk_transcript
    chunk_count = len(chunk_transcript(TRANSCRIPT))
    assert chunk_count > 1
    # Every pass but the last finds nothing; the risk sits in the final line, so the final pass proposes it.
    llm = FakeLLMClient(
        [text_result("Nothing in this part.")] * (chunk_count - 1) + [
            tool_call_result([("c1", "flag_risk", {
                "description": "Load test environment may not be ready.", "severity": "medium",
                "excerpt": "worried the load test environment won't be ready in time",
            })]),
            text_result("Done."),
        ]
    )

    result = process_meetings(pg_conn, entitled_org, llm_client=llm)

    assert result["processed"] == 1 and result["proposals"] == 1
    assert len(llm.sent_messages_log) == chunk_count + 1
    assert f"part 1 of {chunk_count}" in llm.sent_messages_log[0][0]["content"]


def test_the_database_refuses_to_keep_a_transcript_on_a_processed_meeting(pg_conn, entitled_org):
    meeting_id = _stage(pg_conn, entitled_org)

    with pytest.raises(psycopg.errors.CheckViolation):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE meeting_records SET status = 'processed' WHERE id = %s", (meeting_id,))


def test_staging_the_same_meeting_twice_is_idempotent(pg_conn, entitled_org):
    first = _stage(pg_conn, entitled_org)
    second = _stage(pg_conn, entitled_org)

    assert first is not None and second is None


def test_dismissing_a_meeting_discards_its_transcript(pg_conn, entitled_org, atlas):
    meeting_id = _stage(pg_conn, entitled_org, title="Lunch", attendees=[])
    process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))

    assert tools.dismiss_meeting(pg_conn, entitled_org, meeting_id) == {"dismissed": True}
    meeting = _meeting(pg_conn, meeting_id)
    assert (meeting["status"], meeting["transcript_text"]) == ("dismissed", None)


def test_the_agent_requires_the_entitlement(pg_conn, org_id):
    with pytest.raises(EntitlementError):
        process_meetings(pg_conn, org_id, llm_client=FakeLLMClient([]))


# --- consent -------------------------------------------------------------------------------------

def test_analysis_is_off_for_a_new_org_and_nothing_can_be_staged(pg_conn, org_id):
    assert tools.is_meeting_analysis_enabled(pg_conn, org_id) is False
    with pytest.raises(tools.MeetingAnalysisDisabledError):
        _stage(pg_conn, org_id)
    assert pg_conn.execute("SELECT count(*) AS n FROM meeting_records").fetchone()["n"] == 0


def test_a_run_does_nothing_while_analysis_is_off(pg_conn, entitled_org, atlas):
    _stage(pg_conn, entitled_org)
    tools.set_meeting_analysis_enabled(pg_conn, entitled_org, False)

    result = process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))

    assert result == {**EMPTY, "skipped": "meeting_analysis_disabled"}


def test_turning_analysis_off_discards_every_held_transcript_but_keeps_proposals(pg_conn, entitled_org, atlas):
    held = _stage(pg_conn, entitled_org, title="Lunch", attendees=[], external_id="m-held")
    process_meetings(pg_conn, entitled_org, llm_client=FakeLLMClient([]))  # -> needs_attribution
    queued = _stage(pg_conn, entitled_org, external_id="m-queued")
    pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, project_id, target_type, field_name, proposed_value, "
        "rationale, proposed_by) VALUES (%s, %s, 'risk', 'create', '{}', 'kept', 'meeting_agent')",
        (entitled_org, atlas),
    )

    result = tools.set_meeting_analysis_enabled(pg_conn, entitled_org, False)

    assert result == {"meeting_analysis_enabled": False, "transcripts_discarded": 2}
    for meeting_id in (held, queued):
        meeting = _meeting(pg_conn, meeting_id)
        assert (meeting["status"], meeting["transcript_text"]) == ("dismissed", None)
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals").fetchone()["n"] == 1


def test_calendar_connections_start_without_transcript_consent(pg_conn):
    user_id = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('m@x.com', 'x') RETURNING id"
    ).fetchone()["id"]
    row = pg_conn.execute(
        "INSERT INTO user_calendar_connections (user_id, provider, access_token) "
        "VALUES (%s, 'microsoft', 't') RETURNING transcripts_enabled",
        (user_id,),
    ).fetchone()
    assert row["transcripts_enabled"] is False



def test_native_meeting_url_is_carried_into_review_evidence(pg_conn, entitled_org, atlas):
    meeting_id = tools.stage_meeting(
        pg_conn, entitled_org, "teams", "Atlas source link", TRANSCRIPT,
        external_id="source-link-1",
        attendees=[{"name": "Dana Reyes", "email": "dana@acme.com"}],
        source_url="https://teams.microsoft.com/l/meetup-join/abc",
    )
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Load test environment may not be ready.", "severity": "medium",
            "excerpt": "I'm worried the load test environment won't be ready in time.",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    proposal = _proposals(pg_conn, entitled_org, meeting_id)[0]
    assert proposal["evidence_refs"][0]["url"] == "https://teams.microsoft.com/l/meetup-join/abc"



def test_unsafe_native_meeting_url_is_not_emitted_into_review_evidence(pg_conn, entitled_org, atlas):
    meeting_id = tools.stage_meeting(
        pg_conn, entitled_org, "teams", "Atlas unsafe source link", TRANSCRIPT,
        external_id="source-link-unsafe",
        attendees=[{"name": "Dana Reyes", "email": "dana@acme.com"}],
        source_url="https://teams.microsoft.com/l/meetup-join/abc?access_token=secret",
    )
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Load test environment may not be ready.", "severity": "medium",
            "excerpt": "I'm worried the load test environment won't be ready in time.",
        })]),
        text_result("Done."),
    ])

    process_meetings(pg_conn, entitled_org, llm_client=llm)

    proposal = _proposals(pg_conn, entitled_org, meeting_id)[0]
    assert "url" not in proposal["evidence_refs"][0]
