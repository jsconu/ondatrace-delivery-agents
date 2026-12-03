import pytest

from pmo_agents.backlog_ba.tools import accept_deliverable, close_project
from pmo_agents.entitlements import EntitlementError, grant_entitlement
from pmo_agents.retrospective_agent.agent import run_project_retrospective
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project


@pytest.fixture()
def retro_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "retrospective")
    return org_id


def _close_project(conn, org_id, project_id):
    conn.execute("UPDATE projects SET status = 'finalized' WHERE id = %s", (project_id,))
    epic_row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, 'Epic One', 'd', 'epic', 'confirmed_in_scope', "
        "'r', 'done') RETURNING id",
        (project_id,),
    ).fetchone()
    accept_deliverable(conn, project_id, str(epic_row["id"]), "pm@example.com")
    result = close_project(conn, org_id, project_id)
    assert result["closed"] is True


SAVE_SCRIPT = [
    tool_call_result([("c1", "save_retrospective", {
        "overview": "The project shipped the reporting dashboard on schedule.",
        "lessons_learned": ["Get the vendor contract signed earlier next time."],
    })]),
    text_result("Done."),
]


def test_run_raises_when_project_is_not_closed(pg_conn, retro_entitled_org_id):
    project_id = seed_project(pg_conn, retro_entitled_org_id, "Project One")  # 'finalized', not 'closed'

    with pytest.raises(ValueError):
        run_project_retrospective(
            pg_conn, retro_entitled_org_id, project_id, llm_client=FakeLLMClient([text_result("x")]),
        )


def test_scripted_save_call_persists_overview_and_lessons(pg_conn, retro_entitled_org_id):
    project_id = seed_project(pg_conn, retro_entitled_org_id, "Project One")
    _close_project(pg_conn, retro_entitled_org_id, project_id)

    llm = FakeLLMClient(list(SAVE_SCRIPT))
    result = run_project_retrospective(pg_conn, retro_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT overview, lessons_learned FROM project_retrospectives WHERE id = %s",
        (result["retrospective_id"],),
    ).fetchone()
    assert row["overview"] == "The project shipped the reporting dashboard on schedule."
    assert row["lessons_learned"] == ["Get the vendor contract signed earlier next time."]


def test_saved_lessons_become_proposed_org_wide_memories(pg_conn, retro_entitled_org_id):
    project_id = seed_project(pg_conn, retro_entitled_org_id, "Project One")
    _close_project(pg_conn, retro_entitled_org_id, project_id)

    result = run_project_retrospective(
        pg_conn, retro_entitled_org_id, project_id, llm_client=FakeLLMClient(list(SAVE_SCRIPT)),
    )

    rows = pg_conn.execute(
        "SELECT * FROM agent_memories WHERE org_id = %s", (retro_entitled_org_id,)
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["content"] == "Get the vendor contract signed earlier next time."
    assert rows[0]["kind"] == "lesson" and rows[0]["source"] == "retrospective"
    assert rows[0]["status"] == "proposed"  # never active until an Owner approves it
    assert rows[0]["project_id"] is None  # org-wide, so it reaches the NEXT project
    assert str(rows[0]["source_ref"]) == result["retrospective_id"]


def test_fallback_save_when_model_never_calls_save_retrospective(pg_conn, retro_entitled_org_id):
    project_id = seed_project(pg_conn, retro_entitled_org_id, "Project One")
    _close_project(pg_conn, retro_entitled_org_id, project_id)

    llm = FakeLLMClient([text_result("Looked at the history, nothing more to add.")])
    result = run_project_retrospective(pg_conn, retro_entitled_org_id, project_id, llm_client=llm)

    assert result["retrospective_id"] is not None
    row = pg_conn.execute(
        "SELECT overview, lessons_learned FROM project_retrospectives WHERE id = %s",
        (result["retrospective_id"],),
    ).fetchone()
    assert row["overview"] == "Retrospective narrative unavailable this run."
    assert row["lessons_learned"] == []
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM project_retrospectives WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1


def test_entitlement_gate_blocks_retrospective_when_not_granted(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _close_project(pg_conn, org_id, project_id)

    with pytest.raises(EntitlementError):
        run_project_retrospective(pg_conn, org_id, project_id, llm_client=FakeLLMClient([text_result("x")]))
