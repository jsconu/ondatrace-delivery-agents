from pmo_agents.intake import session as session_mod
from pmo_agents.intake.tools import dispatch_tool_call


def test_offer_quick_replies_sets_session_quick_replies(pg_conn, org_id):
    session = session_mod.load_or_create(pg_conn, org_id)
    result = dispatch_tool_call(pg_conn, session, "offer_quick_replies", {"options": ["Yes", "No"]})
    assert result == {"offered": ["Yes", "No"]}
    assert session.quick_replies == ["Yes", "No"]


def test_offer_quick_replies_trims_to_four_and_drops_blanks(pg_conn, org_id):
    session = session_mod.load_or_create(pg_conn, org_id)
    dispatch_tool_call(
        pg_conn, session, "offer_quick_replies",
        {"options": ["A", "  ", "B", "C", "D", "E"]},
    )
    assert session.quick_replies == ["A", "B", "C", "D"]


def test_offer_quick_replies_never_touches_extracted_state_or_projects(pg_conn, org_id):
    session = session_mod.load_or_create(pg_conn, org_id)
    before = dict(session.extracted_state)
    dispatch_tool_call(pg_conn, session, "offer_quick_replies", {"options": ["Yes"]})
    assert session.extracted_state == before

    row = pg_conn.execute(
        "SELECT project_name FROM projects WHERE id = %s", (session.project_id,)
    ).fetchone()
    assert row["project_name"] is None
