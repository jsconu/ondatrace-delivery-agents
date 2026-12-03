from pmo_agents.help_agent.agent import MAX_TRANSCRIPT_MESSAGES, _recent_messages, run_help_turn
from tests.fixtures.personas import FakeLLMClient, text_result


def _user(conn, email="user@example.com"):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    return str(row["id"])


def test_scripted_turn_persists_user_and_assistant_messages(pg_conn):
    user_id = _user(pg_conn)
    llm = FakeLLMClient([text_result("Click the Close project button on the project detail page.")])

    result = run_help_turn(pg_conn, user_id, "How do I close a project?", llm_client=llm)

    assert result["assistant_message"] == "Click the Close project button on the project detail page."
    row = pg_conn.execute(
        "SELECT transcript FROM help_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()
    transcript = row["transcript"]
    assert transcript[0] == {"role": "user", "content": "How do I close a project?"}
    assert transcript[1]["role"] == "assistant"


def test_system_prompt_is_grounded_in_real_readme_content(pg_conn):
    user_id = _user(pg_conn)
    llm = FakeLLMClient([text_result("...")])

    run_help_turn(pg_conn, user_id, "What does the Help page do?", llm_client=llm)

    # Real, specific text pulled from README's Web UI section -- proves the grounding is actually
    # wired, not just described in a docstring.
    assert "Build draft from evidence" in llm.system_log[0]
    assert "Attention Queue" in llm.system_log[0]


def test_second_call_continues_the_same_session(pg_conn):
    user_id = _user(pg_conn)
    run_help_turn(pg_conn, user_id, "First question", llm_client=FakeLLMClient([text_result("First answer")]))
    run_help_turn(pg_conn, user_id, "Second question", llm_client=FakeLLMClient([text_result("Second answer")]))

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM help_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["n"]
    assert count == 1

    transcript = pg_conn.execute(
        "SELECT transcript FROM help_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["transcript"]
    assert len(transcript) == 4  # 2 user + 2 assistant turns, all accumulated


def test_recent_messages_bounds_window_and_always_starts_with_user():
    # Build a long alternating transcript (odd total length, ending on a user message about to be
    # sent) whose total length parity would otherwise slice into a leading assistant message.
    transcript = []
    for i in range(15):
        transcript.append({"role": "user", "content": f"u{i}"})
        transcript.append({"role": "assistant", "content": f"a{i}"})
    transcript.append({"role": "user", "content": "final question"})  # 31 total messages

    window = _recent_messages(transcript, MAX_TRANSCRIPT_MESSAGES)

    assert len(window) <= MAX_TRANSCRIPT_MESSAGES
    assert window[0]["role"] == "user"
    assert window[-1] == {"role": "user", "content": "final question"}


def test_recent_messages_handles_short_transcript_unchanged():
    transcript = [{"role": "user", "content": "hi"}]
    assert _recent_messages(transcript, MAX_TRANSCRIPT_MESSAGES) == transcript
