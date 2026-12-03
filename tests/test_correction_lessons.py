from pmo_agents import mcp_server, result_feedback
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory


def test_personal_corrections_reach_next_attention_read_after_review(pg_conn, org_id, member_id):
    user = {"id": member_id, "email": "reviewer@example.com"}
    def finding(name):
        row = pg_conn.execute(
            "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation) "
            "VALUES (%s, 'shared_risk', 'low', %s, 'Test finding') RETURNING id", (org_id, name)
        ).fetchone()
        return str(row["id"])

    first, second = finding("First"), finding("Second")
    def report(fid):
        result_feedback.record(pg_conn, org_id, "finding", fid, user, "missing_context", "Private note", None)

    def candidates():
        return [c for c in memory.build_memory(pg_conn, org_id, member_id)["lesson_candidates"]
                if c["source_kind"] == "correction"]

    def guidance():
        return mcp_server.what_needs_attention(pg_conn, org_id, member_id).get("personal_review_guidance", [])

    report(first)
    report(first)
    assert not candidates()
    report(second)
    candidate, = candidates()
    assert set(candidate["finding_ids"]) == {first, second}
    assert not guidance()
    memory.accept_personal_lesson(pg_conn, org_id, member_id, candidate["pattern_key"])
    assert guidance() == [candidate["content"]]
    assert "Private note" not in candidate["content"]
    assert not memory.build_shared_memory(pg_conn, org_id).get("personal_lessons")
    pg_conn.execute("DELETE FROM portfolio_findings WHERE id = %s", (first,))
    assert not guidance()
