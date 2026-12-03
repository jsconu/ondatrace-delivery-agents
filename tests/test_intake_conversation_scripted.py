from tests.fixtures.personas import (
    SCRIPTED_RESULTS,
    STAKEHOLDER_MESSAGES,
    VAGUE_FOLLOWUP_TEXT,
    FakeLLMClient,
    text_result,
    tool_call_result,
)

from pmo_agents.intake.agent import run_intake_turn


def test_full_scripted_conversation(pg_conn, entitled_org_id):
    llm = FakeLLMClient(SCRIPTED_RESULTS)
    project_id = None
    results = []

    for message in STAKEHOLDER_MESSAGES:
        result = run_intake_turn(
            pg_conn, entitled_org_id, message, project_id=project_id, llm_client=llm
        )
        results.append(result)
        project_id = result["project_id"]

    # turn-count bound: target under 20 stakeholder turns
    assert len(STAKEHOLDER_MESSAGES) < 20

    # vague answer (turn 4, "Make things better.") gets a SPECIFIC follow-up, not a repeat
    # of the original question
    vague_turn_result = results[3]
    assert vague_turn_result["assistant_message"] == VAGUE_FOLLOWUP_TEXT
    assert vague_turn_result["assistant_message"] != "What are the concrete objectives for this project?"

    # the vague answer must not have been accepted as an objective
    row = pg_conn.execute(
        "SELECT objectives FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    objective_texts = [item["text"] for item in row["objectives"]]
    assert "Make things better" not in objective_texts
    assert "Automate status report generation" in objective_texts

    # budget contradiction (turn 8) must be surfaced (flagged) before the new figure is accepted
    session_row = pg_conn.execute(
        "SELECT contradictions FROM intake_sessions WHERE project_id = %s", (project_id,)
    ).fetchone()
    contradiction_fields = [c["field"] for c in session_row["contradictions"]]
    assert "budget_estimate" in contradiction_fields

    # final turn finalizes the charter with the corrected budget
    assert results[-1]["is_finalized"] is True
    project_row = pg_conn.execute(
        "SELECT status, budget_estimate, sponsor, project_name FROM projects WHERE id = %s",
        (project_id,),
    ).fetchone()
    assert project_row["status"] == "finalized"
    assert project_row["budget_estimate"] == "$500k"
    assert project_row["sponsor"] == "Jane Doe"
    assert project_row["project_name"] == "Ops Dashboard"


def test_stakeholder_is_customer_contact_flag_persists(pg_conn, entitled_org_id):
    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1",
                        "save_charter_draft",
                        {
                            "fields": {
                                "stakeholders": {
                                    "items": [
                                        {
                                            "name": "Alice",
                                            "role": "Account Manager",
                                            "org": "Acme",
                                            "is_customer_contact": True,
                                        },
                                        {
                                            "name": "Bob",
                                            "role": "Engineer",
                                            "org": "Acme",
                                            "is_customer_contact": False,
                                        },
                                    ]
                                }
                            }
                        },
                    )
                ]
            ),
            text_result("Got it, anything else?"),
        ]
    )

    result = run_intake_turn(
        pg_conn, entitled_org_id,
        "Alice owns the customer relationship at Acme, Bob is just an engineer on our side.",
        llm_client=llm,
    )
    project_id = result["project_id"]

    rows = pg_conn.execute(
        "SELECT name, is_customer_contact FROM project_stakeholders WHERE project_id = %s "
        "ORDER BY name",
        (project_id,),
    ).fetchall()
    by_name = {r["name"]: r["is_customer_contact"] for r in rows}
    assert by_name["Alice"] is True
    assert by_name["Bob"] is False


def test_stakeholder_influence_level_persists(pg_conn, entitled_org_id):
    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    (
                        "c1",
                        "save_charter_draft",
                        {
                            "fields": {
                                "stakeholders": {
                                    "items": [
                                        {"name": "Alice", "role": "VP Sales", "influence_level": "high"},
                                        {"name": "Bob", "role": "Engineer", "influence_level": "low"},
                                        {"name": "Carol", "role": "Analyst"},
                                    ]
                                }
                            }
                        },
                    )
                ]
            ),
            text_result("Got it, anything else?"),
        ]
    )

    result = run_intake_turn(
        pg_conn, entitled_org_id,
        "Alice has the most influence here even though Bob is more senior technically; Carol's role isn't clear yet.",
        llm_client=llm,
    )
    project_id = result["project_id"]

    rows = pg_conn.execute(
        "SELECT name, influence_level FROM project_stakeholders WHERE project_id = %s ORDER BY name",
        (project_id,),
    ).fetchall()
    by_name = {r["name"]: r["influence_level"] for r in rows}
    assert by_name["Alice"] == "high"
    assert by_name["Bob"] == "low"


def test_offer_quick_replies_populates_then_resets_next_turn(pg_conn, entitled_org_id):
    """Proves the critical no-stale-chips guarantee: a turn that offers quick replies persists
    them, and the VERY NEXT turn (where the model doesn't call the tool again) clears them --
    a lingering chip from a prior question must never be clickable against a new one."""
    llm = FakeLLMClient(
        [
            tool_call_result([("c1", "offer_quick_replies", {"options": ["Yes", "No", "Not sure"]})]),
            text_result("Is this project customer-facing?"),
        ]
    )
    result = run_intake_turn(pg_conn, entitled_org_id, "We're building an internal tool.", llm_client=llm)
    project_id = result["project_id"]

    row = pg_conn.execute(
        "SELECT quick_replies FROM intake_sessions WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row["quick_replies"] == ["Yes", "No", "Not sure"]

    llm2 = FakeLLMClient([text_result("Great, tell me more about the objectives.")])
    run_intake_turn(pg_conn, entitled_org_id, "No, it's internal only.", project_id=project_id, llm_client=llm2)

    row2 = pg_conn.execute(
        "SELECT quick_replies FROM intake_sessions WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row2["quick_replies"] == []
