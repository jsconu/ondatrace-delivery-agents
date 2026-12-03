from pmo_agents.intake import session as session_mod


def test_quick_replies_defaults_to_empty_list(pg_conn, org_id):
    session = session_mod.load_or_create(pg_conn, org_id)
    assert session.quick_replies == []


def test_quick_replies_round_trips_through_persist(pg_conn, org_id):
    session = session_mod.load_or_create(pg_conn, org_id)
    session.quick_replies = ["Yes", "No", "Not sure"]
    session_mod.persist(pg_conn, session)

    reloaded = session_mod.load_or_create(pg_conn, org_id, session.project_id)
    assert reloaded.quick_replies == ["Yes", "No", "Not sure"]
