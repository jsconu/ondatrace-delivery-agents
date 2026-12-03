import pytest

from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import COACHING_MODE_GUIDANCE, set_operating_mode
from tests.fixtures.comms_fixtures import seed_issue_log_row, seed_risk_register_row, seed_status_report_row
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result


@pytest.fixture()
def comms_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "comms")
    return org_id


def _project(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


def test_reject_then_retry_saves_the_corrected_draft(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1", "save_draft",
                        {
                            "draft_text": "Everything looks fine, minor concerns noted.",
                            "acknowledged_findings": [
                                {"source_type": "status", "source_id": status_id, "classification": "at_risk"}
                            ],
                        },
                    )
                ]
            ),
            tool_call_result(
                [
                    (
                        "c2", "save_draft",
                        {
                            "draft_text": "This project is off_track. Immediate attention needed.",
                            "acknowledged_findings": [
                                {"source_type": "status", "source_id": status_id, "classification": "off_track"}
                            ],
                        },
                    )
                ]
            ),
            text_result("Sent the corrected draft."),
        ]
    )

    result = run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)
    assert result["drafted"] is True

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "off_track" in row["draft_text"]
    assert row["draft_text"] == "This project is off_track. Immediate attention needed."


def test_wrong_self_report_with_no_retry_falls_back_to_correct_data(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1", "save_draft",
                        {
                            "draft_text": "Everything looks fine, minor concerns noted.",
                            "acknowledged_findings": [
                                {"source_type": "status", "source_id": status_id, "classification": "at_risk"}
                            ],
                        },
                    )
                ]
            ),
            text_result("I'm done here."),  # no retry after the rejection
        ]
    )

    result = run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)
    assert result["drafted"] is True

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    # the wrong self-report never reaches the DB -- the fallback (built only from real source
    # data) produced the row instead
    assert "Everything looks fine" not in row["draft_text"]
    assert "off_track" in row["draft_text"]


def test_open_high_severity_issue_requires_acknowledgment_before_save(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    issue_id = seed_issue_log_row(
        pg_conn, project_id, severity="high", status="open", issue_description="Task reopened 6 times."
    )
    source_refs = [{"source_type": "issue", "source_id": issue_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [("c1", "save_draft", {"draft_text": "Everything's fine."})]  # missing acknowledged_findings
            ),
            tool_call_result(
                [
                    (
                        "c2", "save_draft",
                        {
                            "draft_text": "This task has been reopened repeatedly, a real quality risk.",
                            "acknowledged_findings": [
                                {"source_type": "issue", "source_id": issue_id, "classification": "high"}
                            ],
                        },
                    )
                ]
            ),
            text_result("done"),
        ]
    )

    result = run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)
    assert result["drafted"] is True

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1
    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "reopened repeatedly" in row["draft_text"]


def test_escalation_missing_explicit_ask_is_rejected_then_retry_succeeds(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="high", still_open=True)
    source_refs = [{"source_type": "risk", "source_id": risk_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1", "save_draft",
                        {
                            "draft_text": "There's a risk we should discuss.",
                            "acknowledged_findings": [
                                {"source_type": "risk", "source_id": risk_id, "classification": "high"}
                            ],
                        },
                    )
                ]
            ),  # missing explicit_ask -> rejected
            tool_call_result(
                [
                    (
                        "c2", "save_draft",
                        {
                            "draft_text": "Please approve an extra week of runway for vendor X by Friday.",
                            "acknowledged_findings": [
                                {"source_type": "risk", "source_id": risk_id, "classification": "high"}
                            ],
                            "explicit_ask": "Approve an extra week of runway for vendor X by Friday.",
                        },
                    )
                ]
            ),
            text_result("done"),
        ]
    )

    result = run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "escalation", llm_client=llm)
    assert result["drafted"] is True

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "approve an extra week" in row["draft_text"].lower()


def test_non_escalation_audience_schema_has_no_explicit_ask_field():
    from pmo_agents.comms_agent import guardrails, tools
    from pmo_agents.comms_agent.agent import CommsRunContext

    ctx = CommsRunContext(
        org_id="o1", project_id="p1", audience="internal_team", source_refs=[], source_records=[],
        style_config={}, requires_ack=guardrails.SeverityAcknowledgmentRequirement(required=False, findings=[]),
    )
    defs = tools.build_tool_definitions(ctx)
    save_draft_def = next(d for d in defs if d["name"] == "save_draft")
    assert "explicit_ask" not in save_draft_def["input_schema"]["properties"]

    ctx.audience = "escalation"
    defs2 = tools.build_tool_definitions(ctx)
    save_draft_def2 = next(d for d in defs2 if d["name"] == "save_draft")
    assert "explicit_ask" in save_draft_def2["input_schema"]["properties"]
    assert "explicit_ask" in save_draft_def2["input_schema"]["required"]


def test_double_save_draft_call_only_persists_one_row(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    ("c1", "save_draft", {"draft_text": "First."}),
                    ("c2", "save_draft", {"draft_text": "Second."}),
                ]
            ),
            text_result("done"),
        ]
    )
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1


def test_escalation_initial_message_names_known_customer_contact(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="high", still_open=True)
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, is_customer_contact) "
        "VALUES (%s, 'Alice Chen', 'Account Manager', true)",
        (project_id,),
    )
    source_refs = [{"source_type": "risk", "source_id": risk_id}]

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1", "save_draft",
                        {
                            "draft_text": "Please approve a scope reduction by Friday.",
                            "acknowledged_findings": [
                                {"source_type": "risk", "source_id": risk_id, "classification": "high"}
                            ],
                            "explicit_ask": "Approve a scope reduction by Friday.",
                        },
                    )
                ]
            ),
            text_result("Sent."),
        ]
    )

    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "escalation", llm_client=llm)

    initial_message = llm.sent_messages_log[0][0]["content"]
    assert "Alice Chen" in initial_message


def test_initial_message_states_no_customer_contact_when_none_recorded(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient([text_result("Nothing to add.")])
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    initial_message = llm.sent_messages_log[0][0]["content"]
    assert "No customer relationship contact is recorded" in initial_message
    assert "No stakeholder influence levels are recorded" in initial_message


def test_client_stakeholder_initial_message_names_known_influence_level(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, influence_level) "
        "VALUES (%s, 'Priya Natarajan', 'VP Sales', 'high')",
        (project_id,),
    )
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient([text_result("Nothing to add.")])
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "client_stakeholder", llm_client=llm)

    initial_message = llm.sent_messages_log[0][0]["content"]
    assert "Priya Natarajan" in initial_message
    assert "high" in initial_message


def test_fallback_save_when_model_never_calls_save_draft(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient([text_result("Looked at it, nothing to add.")])
    result = run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    assert result["iteration_limit_reached"] is False
    row = pg_conn.execute(
        "SELECT approval_status FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert row["approval_status"] == "draft"


def test_coaching_mode_project_gets_guidance_in_system_prompt(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)
    set_operating_mode(pg_conn, project_id, "coaching")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient([text_result("Nothing to add.")])
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_autonomous_mode_project_has_no_coaching_guidance(pg_conn, comms_entitled_org_id):
    project_id = _project(pg_conn, comms_entitled_org_id)  # default operating_mode
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    source_refs = [{"source_type": "status", "source_id": status_id}]

    llm = FakeLLMClient([text_result("Nothing to add.")])
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    assert COACHING_MODE_GUIDANCE not in llm.system_log[0]


def test_org_level_draft_with_no_resolvable_project_falls_back_to_autonomous_framing(
    pg_conn, comms_entitled_org_id
):
    # Two different projects contributing source records -> derive_project_id's "disagreeing ids"
    # case returns None -- there's no single project's mode to apply, so this must fall back to
    # the autonomous/no-guidance framing even though one of the two projects is coaching-mode.
    project_a = _project(pg_conn, comms_entitled_org_id)
    project_b = _project(pg_conn, comms_entitled_org_id)
    set_operating_mode(pg_conn, project_a, "coaching")
    status_a = seed_status_report_row(pg_conn, project_a, overall_status="on_track")
    status_b = seed_status_report_row(pg_conn, project_b, overall_status="on_track")
    source_refs = [
        {"source_type": "status", "source_id": status_a},
        {"source_type": "status", "source_id": status_b},
    ]

    llm = FakeLLMClient([text_result("Nothing to add.")])
    run_comms_draft(pg_conn, comms_entitled_org_id, source_refs, "internal_team", llm_client=llm)

    assert COACHING_MODE_GUIDANCE not in llm.system_log[0]
