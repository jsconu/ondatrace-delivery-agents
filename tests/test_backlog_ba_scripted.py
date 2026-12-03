import json
from datetime import date, timedelta

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.backlog_ba.agent import handle_inbound_request, run_grooming, run_initial_decomposition
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import COACHING_MODE_GUIDANCE, set_operating_mode
from pmo_agents.schedule.tools import create_milestone
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result


@pytest.fixture()
def backlog_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "backlog_ba")
    return org_id


def _create_finalized_project(conn, org_id, objectives, scope_in, scope_out=None):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, objectives, scope_in, scope_out, status) "
        "VALUES (%s, %s, %s, %s, %s, 'finalized') RETURNING id",
        (org_id, "Test Project", Jsonb(objectives), Jsonb(scope_in), Jsonb(scope_out or [])),
    ).fetchone()
    return str(row["id"])


def test_decomposition_produces_multiple_stories_per_objective(pg_conn, backlog_entitled_org_id):
    objectives = [
        {"text": "Automate report generation", "confidence": "confirmed"},
        {"text": "Reduce manual data entry", "confidence": "confirmed"},
        {"text": "Improve visibility into status", "confidence": "confirmed"},
    ]
    scope_in = [{"text": "Reporting dashboard", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    def epic_and_stories(n: int, epic_title: str, story_titles: list[str]):
        calls = [
            (f"e{n}", "create_or_update_item", {
                "title": epic_title, "description": f"Epic for {epic_title}", "type": "epic",
                "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": [],
            })
        ]
        for i, title in enumerate(story_titles):
            calls.append((f"s{n}{i}", "create_or_update_item", {
                "title": title, "description": f"Story: {title}", "type": "story",
                "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": [f"{title} works as described"],
            }))
        return tool_call_result(calls)

    scripted = [
        tool_call_result([("c1", "get_charter", {})]),
        epic_and_stories(1, "Objective: Automate report generation",
                          ["Build automated report scheduler", "Add report template engine"]),
        epic_and_stories(2, "Objective: Reduce manual data entry",
                          ["Add bulk import", "Auto-fill from prior entries"]),
        epic_and_stories(3, "Objective: Improve visibility into status",
                          ["Build status dashboard", "Add status change notifications"]),
        text_result("Backlog created from the charter's 3 objectives."),
    ]
    llm = FakeLLMClient(scripted)

    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    rows = pg_conn.execute(
        "SELECT type, acceptance_criteria FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchall()
    epics = [r for r in rows if r["type"] == "epic"]
    stories = [r for r in rows if r["type"] == "story"]
    assert len(epics) == 3
    assert len(stories) == 6
    for story in stories:
        assert len(story["acceptance_criteria"]) > 0


def test_story_with_no_acceptance_criteria_is_rejected_then_retry_succeeds(pg_conn, backlog_entitled_org_id):
    # Found via a live-API run that produced a story with an empty acceptance_criteria array --
    # the input_schema's "required" list can't force a non-empty array, so dispatch itself must
    # reject it (same "reject with an error, never silently accept" idiom as Comms Agent's
    # severity-acknowledgment guardrail and Risk Agent's narrowed upsert_risk schema).
    objectives = [{"text": "Improve reporting", "confidence": "confirmed"}]
    scope_in = [{"text": "Report export", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    scripted = [
        tool_call_result([
            ("c1", "create_or_update_item", {
                "title": "Build report export", "description": "Let users export reports",
                "type": "story", "scope_fit": "confirmed_in_scope",
                "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": [],
            })
        ]),
        tool_call_result([
            ("c2", "create_or_update_item", {
                "title": "Build report export", "description": "Let users export reports",
                "type": "story", "scope_fit": "confirmed_in_scope",
                "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": ["Export button produces a downloadable CSV"],
            })
        ]),
        text_result("Created the story with acceptance criteria."),
    ]
    llm = FakeLLMClient(scripted)

    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    rows = pg_conn.execute(
        "SELECT acceptance_criteria FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchall()
    assert len(rows) == 1  # the rejected first call never inserted a row
    assert len(rows[0]["acceptance_criteria"]) > 0


def test_out_of_scope_request_is_flagged_not_added_to_backlog(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Track marketing campaign requests", "confidence": "confirmed"}]
    scope_in = [{"text": "Request queue and status view", "confidence": "confirmed"}]
    scope_out = [{"text": "Budget/spend tracking", "confidence": "confirmed"}]
    project_id = _create_finalized_project(
        pg_conn, backlog_entitled_org_id, objectives, scope_in, scope_out
    )

    scripted = [
        tool_call_result([("c1", "get_charter", {})]),
        tool_call_result([
            ("c2", "create_or_update_item", {
                "title": "Add budget tracking", "description": "Track project spend against budget",
                "type": "story", "scope_fit": "out_of_scope",
                "scope_fit_reasoning": "Explicitly listed in the charter's scope_out",
            })
        ]),
        text_result("This is out of scope per the charter — flagged for a decision, not added."),
    ]
    llm = FakeLLMClient(scripted)

    handle_inbound_request(
        pg_conn, backlog_entitled_org_id, project_id,
        "Can we also track budget spend against the project?", llm_client=llm,
    )

    backlog_count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert backlog_count == 0

    decision_row = pg_conn.execute(
        "SELECT backlog_item_id, reasoning FROM scope_decisions_queue WHERE project_id = %s",
        (project_id,),
    ).fetchone()
    assert decision_row is not None
    assert decision_row["backlog_item_id"] is None
    assert "budget" in decision_row["reasoning"].lower()


def test_overlapping_request_merges_into_existing_item_not_duplicated(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Improve reporting", "confidence": "confirmed"}]
    scope_in = [{"text": "Report export", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    existing_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, %s, %s, 'story', 'confirmed_in_scope', "
        "'from charter', 'backlog') RETURNING id",
        (project_id, "Add CSV export", "Let users export report data as CSV"),
    ).fetchone()
    existing_id = str(existing_row["id"])

    scripted = [
        tool_call_result([("c1", "find_similar_items", {"request_text": "Can we export data as CSV?"})]),
        tool_call_result([
            ("c2", "create_or_update_item", {
                "backlog_item_id": existing_id, "title": "Add CSV export",
                "description": "Let users export report data as CSV, requested again by another team",
                "type": "story", "scope_fit": "confirmed_in_scope",
                "scope_fit_reasoning": "Same request as existing item, merged",
                "acceptance_criteria": ["CSV export available from report view"],
            })
        ]),
        text_result("This matches an existing item — merged rather than creating a duplicate."),
    ]
    llm = FakeLLMClient(scripted)

    handle_inbound_request(
        pg_conn, backlog_entitled_org_id, project_id, "Can we export data as CSV?", llm_client=llm
    )

    backlog_count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert backlog_count == 1

    updated_row = pg_conn.execute(
        "SELECT acceptance_criteria FROM backlog_items WHERE id = %s", (existing_id,)
    ).fetchone()
    assert len(updated_row["acceptance_criteria"]) > 0


def test_customer_facing_persists_on_create_and_survives_an_update_that_omits_it(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Improve reporting", "confidence": "confirmed"}]
    scope_in = [{"text": "Report export", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    scripted_create = [
        tool_call_result([("c1", "find_similar_items", {"request_text": "Add CSV export"})]),
        tool_call_result([
            ("c2", "create_or_update_item", {
                "title": "Add CSV export", "description": "Let users export report data as CSV",
                "type": "story", "scope_fit": "confirmed_in_scope",
                "scope_fit_reasoning": "From charter", "acceptance_criteria": ["CSV export available"],
                "customer_facing": True,
            })
        ]),
        text_result("Created."),
    ]
    handle_inbound_request(
        pg_conn, backlog_entitled_org_id, project_id, "Add CSV export", llm_client=FakeLLMClient(scripted_create)
    )

    row = pg_conn.execute(
        "SELECT id, customer_facing FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row["customer_facing"] is True
    item_id = str(row["id"])

    # An update call that OMITS customer_facing entirely must not silently reset it to false.
    scripted_update = [
        tool_call_result([("c3", "find_similar_items", {"request_text": "Add CSV export"})]),
        tool_call_result([
            ("c4", "create_or_update_item", {
                "backlog_item_id": item_id, "title": "Add CSV export",
                "description": "Let users export report data as CSV, tweaked wording",
                "type": "story", "scope_fit": "confirmed_in_scope",
                "scope_fit_reasoning": "Same item, minor edit", "acceptance_criteria": ["CSV export available"],
            })
        ]),
        text_result("Updated."),
    ]
    handle_inbound_request(
        pg_conn, backlog_entitled_org_id, project_id, "Add CSV export", llm_client=FakeLLMClient(scripted_update)
    )

    updated_row = pg_conn.execute(
        "SELECT customer_facing FROM backlog_items WHERE id = %s", (item_id,)
    ).fetchone()
    assert updated_row["customer_facing"] is True


def test_pinned_item_rank_survives_across_grooming_runs(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    def seed(title, value_score, pinned=False, rank=None):
        pg_conn.execute(
            "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
            "scope_fit_reasoning, status, pinned_override, priority_rank, priority_inputs) "
            "VALUES (%s, %s, %s, 'story', 'confirmed_in_scope', 'seed', 'backlog', %s, %s, %s)",
            (project_id, title, title, pinned, rank, Jsonb({
                "value_score": value_score, "effort_estimate": "M", "dependency_urgency": 0,
            })),
        )

    seed("Item A", 5)
    seed("Item B (pinned)", 1, pinned=True, rank=2)
    seed("Item C", 4)
    seed("Item D", 3)
    seed("Item E", 2)

    no_op_llm = FakeLLMClient([text_result("Nothing needs attention this cycle.")])
    run_grooming(pg_conn, backlog_entitled_org_id, project_id, llm_client=no_op_llm)

    pinned_row = pg_conn.execute(
        "SELECT priority_rank FROM backlog_items WHERE title = 'Item B (pinned)'"
    ).fetchone()
    assert pinned_row["priority_rank"] == 2

    # scramble another item's score and groom again — pinned rank must still hold
    pg_conn.execute(
        "UPDATE backlog_items SET priority_inputs = %s WHERE title = 'Item A'",
        (Jsonb({"value_score": 1, "effort_estimate": "M", "dependency_urgency": 0}),),
    )
    no_op_llm_2 = FakeLLMClient([text_result("Nothing needs attention this cycle.")])
    run_grooming(pg_conn, backlog_entitled_org_id, project_id, llm_client=no_op_llm_2)

    pinned_row_2 = pg_conn.execute(
        "SELECT priority_rank FROM backlog_items WHERE title = 'Item B (pinned)'"
    ).fetchone()
    assert pinned_row_2["priority_rank"] == 2


def test_coaching_mode_decomposition_gets_guidance_in_system_prompt(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    set_operating_mode(pg_conn, project_id, "coaching")

    llm = FakeLLMClient([text_result("Done.")])
    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_coaching_mode_inbound_request_gets_guidance_in_system_prompt(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    set_operating_mode(pg_conn, project_id, "coaching")

    llm = FakeLLMClient([text_result("Done.")])
    handle_inbound_request(pg_conn, backlog_entitled_org_id, project_id, "A new request", llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_coaching_mode_grooming_gets_guidance_in_system_prompt(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    set_operating_mode(pg_conn, project_id, "coaching")

    llm = FakeLLMClient([text_result("Nothing needs attention this cycle.")])
    run_grooming(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_autonomous_mode_decomposition_has_no_coaching_guidance(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)

    llm = FakeLLMClient([text_result("Done.")])
    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE not in llm.system_log[0]


# --- PM-interview-calibrated: milestone-impact change control (Phase 33) --------------------

def test_decomposition_proposing_item_under_committed_milestone_queues_instead_of_writing(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Ship the launch feature", "confidence": "confirmed"}]
    scope_in = [{"text": "Launch feature", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    milestone_id = create_milestone(pg_conn, project_id, "Launch", target_date=date.today() + timedelta(days=30))

    scripted = [
        tool_call_result([
            ("c1", "create_or_update_item", {
                "title": "Launch feature story", "description": "d", "type": "story",
                "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": ["works"], "linked_milestone_id": milestone_id,
            })
        ]),
        text_result("Queued for approval since it touches a committed milestone."),
    ]
    llm = FakeLLMClient(scripted)

    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    backlog_count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert backlog_count == 0

    request_row = pg_conn.execute(
        "SELECT status, milestone_id FROM milestone_change_requests WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert request_row is not None
    assert request_row["status"] == "pending"
    assert str(request_row["milestone_id"]) == milestone_id

    assert "queued_for_approval" in json.dumps(llm.sent_messages_log[-1], default=str)


def test_same_scenario_against_uncommitted_milestone_writes_normally(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Ship the launch feature", "confidence": "confirmed"}]
    scope_in = [{"text": "Launch feature", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    milestone_id = create_milestone(pg_conn, project_id, "Someday", target_date=None)

    scripted = [
        tool_call_result([
            ("c1", "create_or_update_item", {
                "title": "Launch feature story", "description": "d", "type": "story",
                "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "From charter objective",
                "acceptance_criteria": ["works"], "linked_milestone_id": milestone_id,
            })
        ]),
        text_result("Created."),
    ]
    llm = FakeLLMClient(scripted)

    run_initial_decomposition(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    backlog_count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert backlog_count == 1

    request_count = pg_conn.execute(
        "SELECT count(*) AS n FROM milestone_change_requests WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert request_count == 0


def test_grooming_wording_only_edit_on_milestone_linked_item_writes_normally(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    milestone_id = create_milestone(pg_conn, project_id, "Launch", target_date=date.today() + timedelta(days=30))

    existing_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status, linked_milestone_id, acceptance_criteria) "
        "VALUES (%s, %s, %s, 'story', 'confirmed_in_scope', 'reason', 'backlog', %s, %s) RETURNING id",
        (project_id, "Existing item", "old description", milestone_id, Jsonb(["works"])),
    ).fetchone()
    existing_id = str(existing_row["id"])

    scripted = [
        tool_call_result([
            ("c1", "create_or_update_item", {
                "backlog_item_id": existing_id, "title": "Existing item",
                "description": "clarified description wording", "type": "story",
                "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "reason",
                "acceptance_criteria": ["works"],
            })
        ]),
        text_result("Nothing else needs attention."),
    ]
    llm = FakeLLMClient(scripted)

    run_grooming(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT description FROM backlog_items WHERE id = %s", (existing_id,)
    ).fetchone()
    assert row["description"] == "clarified description wording"

    request_count = pg_conn.execute(
        "SELECT count(*) AS n FROM milestone_change_requests WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert request_count == 0


def test_reassigning_milestone_linked_item_to_out_of_scope_queues_not_written_to_scope_decisions(pg_conn, backlog_entitled_org_id):
    objectives = [{"text": "Objective", "confidence": "confirmed"}]
    scope_in = [{"text": "Scope", "confidence": "confirmed"}]
    project_id = _create_finalized_project(pg_conn, backlog_entitled_org_id, objectives, scope_in)
    milestone_id = create_milestone(pg_conn, project_id, "Launch", target_date=date.today() + timedelta(days=30))

    existing_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status, linked_milestone_id, acceptance_criteria) "
        "VALUES (%s, %s, %s, 'story', 'confirmed_in_scope', 'reason', 'backlog', %s, %s) RETURNING id",
        (project_id, "Existing item", "description", milestone_id, Jsonb(["works"])),
    ).fetchone()
    existing_id = str(existing_row["id"])

    scripted = [
        tool_call_result([
            ("c1", "create_or_update_item", {
                "backlog_item_id": existing_id, "title": "Existing item", "description": "description",
                "type": "story", "scope_fit": "out_of_scope",
                "scope_fit_reasoning": "Turns out this is out of scope after all",
            })
        ]),
        text_result("Queued for approval since it touches a committed milestone."),
    ]
    llm = FakeLLMClient(scripted)

    run_grooming(pg_conn, backlog_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute("SELECT scope_fit FROM backlog_items WHERE id = %s", (existing_id,)).fetchone()
    assert row["scope_fit"] == "confirmed_in_scope"  # untouched -- queued, not applied

    scope_decision_count = pg_conn.execute(
        "SELECT count(*) AS n FROM scope_decisions_queue WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert scope_decision_count == 0

    request_row = pg_conn.execute(
        "SELECT status FROM milestone_change_requests WHERE project_id = %s AND backlog_item_id = %s",
        (project_id, existing_id),
    ).fetchone()
    assert request_row is not None
    assert request_row["status"] == "pending"
