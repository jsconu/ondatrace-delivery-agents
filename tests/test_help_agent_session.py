from pmo_agents.help_agent.session import fetch_transcript, load_or_create, persist


def _user(conn, email="user@example.com"):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    return str(row["id"])


def test_load_or_create_creates_a_fresh_session(pg_conn):
    user_id = _user(pg_conn)
    session = load_or_create(pg_conn, user_id)
    assert session.user_id == user_id
    assert session.transcript == []


def test_load_or_create_returns_same_session_with_accumulated_transcript(pg_conn):
    user_id = _user(pg_conn)
    session = load_or_create(pg_conn, user_id)
    session.transcript.append({"role": "user", "content": "hello"})
    persist(pg_conn, session)

    reloaded = load_or_create(pg_conn, user_id)
    assert reloaded.id == session.id
    assert reloaded.transcript == [{"role": "user", "content": "hello"}]


def test_different_users_get_independent_sessions(pg_conn):
    user_a = _user(pg_conn, "a@example.com")
    user_b = _user(pg_conn, "b@example.com")

    session_a = load_or_create(pg_conn, user_a)
    session_a.transcript.append({"role": "user", "content": "a's message"})
    persist(pg_conn, session_a)

    session_b = load_or_create(pg_conn, user_b)
    assert session_b.id != session_a.id
    assert session_b.transcript == []


def test_fetch_transcript_empty_for_user_with_no_session_and_creates_nothing(pg_conn):
    user_id = _user(pg_conn)
    assert fetch_transcript(pg_conn, user_id) == []

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM help_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["n"]
    assert count == 0


def test_fetch_transcript_returns_persisted_content(pg_conn):
    user_id = _user(pg_conn)
    session = load_or_create(pg_conn, user_id)
    session.transcript.append({"role": "user", "content": "hi"})
    session.transcript.append({"role": "assistant", "content": [{"type": "text", "text": "hello!"}]})
    persist(pg_conn, session)

    assert fetch_transcript(pg_conn, user_id) == session.transcript
