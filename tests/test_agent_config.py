from pmo_agents.agent_config import get_config, set_config


def test_returns_none_when_no_config_exists(pg_conn, org_id):
    assert get_config(pg_conn, "intake", "question_tree", org_id) is None


def test_global_default_is_returned_when_no_org_override(pg_conn, org_id):
    set_config(pg_conn, "intake", "question_tree", {"version": 1}, org_id=None)
    assert get_config(pg_conn, "intake", "question_tree", org_id) == {"version": 1}


def test_org_override_takes_precedence_over_default(pg_conn, org_id):
    set_config(pg_conn, "intake", "question_tree", {"version": 1}, org_id=None)
    set_config(pg_conn, "intake", "question_tree", {"version": 2}, org_id=org_id)
    assert get_config(pg_conn, "intake", "question_tree", org_id) == {"version": 2}
    # a different org still gets the global default
    other_row = pg_conn.execute(
        "INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id"
    ).fetchone()
    assert get_config(pg_conn, "intake", "question_tree", str(other_row["id"])) == {"version": 1}


def test_set_config_upserts_default(pg_conn):
    set_config(pg_conn, "intake", "question_tree", {"version": 1}, org_id=None)
    set_config(pg_conn, "intake", "question_tree", {"version": 3}, org_id=None)
    assert get_config(pg_conn, "intake", "question_tree", None) == {"version": 3}


def test_set_config_upserts_org_override(pg_conn, org_id):
    set_config(pg_conn, "intake", "question_tree", {"version": 2}, org_id=org_id)
    set_config(pg_conn, "intake", "question_tree", {"version": 4}, org_id=org_id)
    assert get_config(pg_conn, "intake", "question_tree", org_id) == {"version": 4}
