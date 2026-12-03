"""source_access.audiences: the one place the Personal Source rule is applied to evidence. Every kind
of reference narrows an item's audience, and anything it can't check fails closed."""

from pmo_agents.source_access import ACCEPTED_FROM_OWN_SOURCES, EVERYONE, audiences, evidence_readers


def _user(conn, org_id, email):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (uid, org_id))
    return uid


def _message(conn, org_id, owner=None, body="Vendor slips two weeks."):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body, is_personal, owner_user_id) VALUES (%s, 'email', %s, %s, %s) "
        "RETURNING id", (org_id, body, owner is not None, owner)).fetchone()["id"])


def _task_source(conn, org_id, message_id=None):
    project = conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Atlas', 'finalized') "
                           "RETURNING id", (org_id,)).fetchone()["id"]
    task = conn.execute("INSERT INTO tasks (project_id, title, status) VALUES (%s, 'Ship', 'in_progress') RETURNING id",
                        (project,)).fetchone()["id"]
    return str(conn.execute("INSERT INTO task_sources (task_id, source, source_key, label, source_message_id) "
                            "VALUES (%s, 'jira', 'ATL-1', 'ATL-1', %s) RETURNING id", (task, message_id)).fetchone()["id"])


def test_one_batch_answers_every_item(pg_conn, org_id):
    pm = _user(pg_conn, org_id, "pm@x.com")
    shared, own = _message(pg_conn, org_id), _message(pg_conn, org_id, owner=pm)
    result = audiences(pg_conn, org_id, {"shared": [{"message_id": shared}], "own": [{"inbox_message_id": own}],
                                         "both": [{"message_id": shared}, {"message_id": own}], "none": []})
    assert result == {"shared": EVERYONE, "own": frozenset({pm}), "both": frozenset({pm}), "none": EVERYONE}


def test_an_imported_task_source_follows_the_message_it_came_from(pg_conn, org_id):
    pm = _user(pg_conn, org_id, "pm@x.com")
    plain, personal = _task_source(pg_conn, org_id), _task_source(pg_conn, org_id, _message(pg_conn, org_id, owner=pm))
    result = audiences(pg_conn, org_id, {"plain": [{"task_source_id": plain}],
                                         "personal": [{"task_source_id": personal}],
                                         "gone": [{"task_source_id": "00000000-0000-0000-0000-000000000000"}]})
    assert result == {"plain": EVERYONE, "personal": frozenset({pm}), "gone": frozenset()}


def test_copied_text_with_no_source_to_check_is_hidden(pg_conn, org_id):
    assert evidence_readers(pg_conn, org_id, [{"source": "email", "body": "From my inbox: budget cut"}]) == frozenset()
    assert evidence_readers(pg_conn, org_id, [{"url": "https://example.com", "excerpt": "Release notes"}]) is EVERYONE


def test_an_accepted_fact_marker_releases_its_record(pg_conn, org_id):
    pm = _user(pg_conn, org_id, "pm@x.com")
    shared = _message(pg_conn, org_id)
    refs = [{"kind": ACCEPTED_FROM_OWN_SOURCES, "accepted_by": pm}, {"message_id": shared}]
    assert evidence_readers(pg_conn, org_id, refs) is EVERYONE


def test_an_edited_source_version_fails_closed(pg_conn, org_id):
    shared = _message(pg_conn, org_id)
    assert evidence_readers(pg_conn, org_id, [{"message_id": shared, "source_body_hash": "not-the-current-text"}]) == frozenset()
