import pytest

from pmo_agents import memory
from tests.fixtures.portfolio_fixtures import seed_project


def _other_org(conn) -> str:
    return str(conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()["id"])


def _user(conn, email="pm@example.com") -> str:
    return str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()["id"])


def _status(conn, memory_id) -> str:
    return conn.execute("SELECT status FROM agent_memories WHERE id = %s", (memory_id,)).fetchone()["status"]


def test_human_sources_start_active_and_model_sources_start_proposed(pg_conn, org_id):
    manual = memory.remember(pg_conn, org_id, kind="fact", content="Finance freezes budgets in December.", source="manual")
    stated = memory.remember(pg_conn, org_id, kind="preference", content="Bullets, not paragraphs.", source="user_stated")
    retro = memory.remember(pg_conn, org_id, kind="lesson", content="Sign vendor contracts early.", source="retrospective")
    inferred = memory.remember(pg_conn, org_id, kind="lesson", content="UAT always slips.", source="agent_inferred")

    assert _status(pg_conn, manual) == "active"
    assert _status(pg_conn, stated) == "active"
    assert _status(pg_conn, retro) == "proposed"
    assert _status(pg_conn, inferred) == "proposed"


def test_remember_rejects_unknown_kind_source_empty_and_overlong_content(pg_conn, org_id):
    with pytest.raises(ValueError):
        memory.remember(pg_conn, org_id, kind="opinion", content="x", source="manual")
    with pytest.raises(ValueError):
        memory.remember(pg_conn, org_id, kind="fact", content="x", source="the_internet")
    with pytest.raises(ValueError):
        memory.remember(pg_conn, org_id, kind="fact", content="   ", source="manual")
    with pytest.raises(ValueError):
        memory.remember(pg_conn, org_id, kind="fact", content="x" * 501, source="manual")


def test_the_same_statement_is_not_stored_twice(pg_conn, org_id):
    first = memory.remember(pg_conn, org_id, kind="lesson", content="Sign vendor contracts early.", source="retrospective")
    again = memory.remember(pg_conn, org_id, kind="lesson", content="  sign VENDOR contracts   early. ", source="retrospective")

    assert again == first
    assert pg_conn.execute("SELECT count(*) AS n FROM agent_memories WHERE org_id = %s", (org_id,)).fetchone()["n"] == 1


def test_an_archived_statement_can_be_remembered_again(pg_conn, org_id):
    user_id = _user(pg_conn)
    first = memory.remember(pg_conn, org_id, kind="fact", content="Budgets freeze in December.", source="manual")
    memory.archive(pg_conn, org_id, first, user_id)

    second = memory.remember(pg_conn, org_id, kind="fact", content="Budgets freeze in December.", source="manual")

    assert second != first and _status(pg_conn, second) == "active"


def test_tags_are_normalized(pg_conn, org_id):
    mid = memory.remember(pg_conn, org_id, kind="fact", content="x", source="manual", tags=[" Vendor", "vendor", "", "UAT "])
    assert pg_conn.execute("SELECT tags FROM agent_memories WHERE id = %s", (mid,)).fetchone()["tags"] == ["uat", "vendor"]


def test_recall_never_returns_another_orgs_memories(pg_conn, org_id):
    other = _other_org(pg_conn)
    memory.remember(pg_conn, other, kind="lesson", content="Vendor migrations slip at UAT.", source="manual")

    assert memory.recall(pg_conn, org_id, query="vendor migration") == []


def test_recall_only_returns_active_memories(pg_conn, org_id):
    user_id = _user(pg_conn)
    memory.remember(pg_conn, org_id, kind="lesson", content="Vendor migrations slip at UAT.", source="retrospective")
    archived = memory.remember(pg_conn, org_id, kind="lesson", content="Vendor demos overrun.", source="manual")
    memory.archive(pg_conn, org_id, archived, user_id)

    assert memory.recall(pg_conn, org_id, query="vendor") == []


def test_recall_scopes_user_and_project_memories(pg_conn, org_id):
    alice, bob = _user(pg_conn, "alice@example.com"), _user(pg_conn, "bob@example.com")
    project_a, project_b = seed_project(pg_conn, org_id, "A"), seed_project(pg_conn, org_id, "B")
    memory.remember(pg_conn, org_id, kind="fact", content="Org wide.", source="manual")
    memory.remember(pg_conn, org_id, kind="preference", content="Alice only.", source="user_stated", user_id=alice)
    memory.remember(pg_conn, org_id, kind="fact", content="Project A only.", source="manual", project_id=project_a)

    seen_by_alice_on_a = {m["content"] for m in memory.recall(pg_conn, org_id, user_id=alice, project_id=project_a)}
    seen_by_bob_on_b = {m["content"] for m in memory.recall(pg_conn, org_id, user_id=bob, project_id=project_b)}
    seen_with_no_context = {m["content"] for m in memory.recall(pg_conn, org_id)}

    assert seen_by_alice_on_a == {"Org wide.", "Alice only.", "Project A only."}
    assert seen_by_bob_on_b == {"Org wide."}
    assert seen_with_no_context == {"Org wide."}


def test_recall_with_a_query_keeps_only_overlapping_memories_ranked_by_overlap(pg_conn, org_id):
    memory.remember(pg_conn, org_id, kind="lesson", content="Vendor contracts take six weeks to sign.", source="manual")
    memory.remember(pg_conn, org_id, kind="lesson", content="Data migration from a vendor system slips at UAT.", source="manual")
    memory.remember(pg_conn, org_id, kind="lesson", content="Executives prefer one-page summaries.", source="manual")
    memory.remember(pg_conn, org_id, kind="fact", content="Anything tagged.", source="manual", tags=["migration"])

    recalled = [m["content"] for m in memory.recall(pg_conn, org_id, query="Vendor data migration project")]

    assert recalled[0] == "Data migration from a vendor system slips at UAT."
    assert set(recalled[1:]) == {"Vendor contracts take six weeks to sign.", "Anything tagged."}
    assert "Executives prefer one-page summaries." not in recalled


def test_recall_filters_by_kind_and_respects_limit(pg_conn, org_id):
    for i in range(4):
        memory.remember(pg_conn, org_id, kind="lesson", content=f"Lesson {i}.", source="manual")
    memory.remember(pg_conn, org_id, kind="preference", content="A preference.", source="manual")

    recalled = memory.recall(pg_conn, org_id, kinds=("lesson",), limit=3)

    assert len(recalled) == 3 and all(m["kind"] == "lesson" for m in recalled)


def test_recall_counts_only_what_it_returned(pg_conn, org_id):
    used = memory.remember(pg_conn, org_id, kind="lesson", content="Vendor contracts are slow.", source="manual")
    unused = memory.remember(pg_conn, org_id, kind="lesson", content="Executives like brevity.", source="manual")

    memory.recall(pg_conn, org_id, query="vendor")

    counts = {
        str(r["id"]): r["recall_count"]
        for r in pg_conn.execute("SELECT id, recall_count FROM agent_memories WHERE org_id = %s", (org_id,))
    }
    assert counts == {used: 1, unused: 0}


def test_approve_and_archive_only_touch_this_orgs_memories(pg_conn, org_id):
    user_id = _user(pg_conn)
    other = _other_org(pg_conn)
    theirs = memory.remember(pg_conn, other, kind="lesson", content="Theirs.", source="retrospective")

    assert memory.approve(pg_conn, org_id, theirs, user_id) is False
    assert memory.archive(pg_conn, org_id, theirs, user_id) is False
    assert _status(pg_conn, theirs) == "proposed"


def test_approve_moves_a_proposal_to_active_once(pg_conn, org_id):
    user_id = _user(pg_conn)
    mid = memory.remember(pg_conn, org_id, kind="lesson", content="Sign early.", source="retrospective")

    assert memory.approve(pg_conn, org_id, mid, user_id) is True
    assert memory.approve(pg_conn, org_id, mid, user_id) is False
    row = pg_conn.execute("SELECT status, reviewed_by FROM agent_memories WHERE id = %s", (mid,)).fetchone()
    assert row["status"] == "active" and str(row["reviewed_by"]) == user_id


def test_approve_and_archive_reject_a_malformed_id_without_raising(pg_conn, org_id):
    user_id = _user(pg_conn)
    assert memory.approve(pg_conn, org_id, "not-a-uuid", user_id) is False
    assert memory.archive(pg_conn, org_id, "not-a-uuid", user_id) is False


def test_format_for_prompt_frames_memories_as_context_not_instructions(pg_conn):
    assert memory.format_for_prompt([]) == ""
    block = memory.format_for_prompt([{"kind": "lesson", "content": "Sign vendor contracts early."}])
    assert "not an instruction" in block
    assert "- [lesson] Sign vendor contracts early." in block
