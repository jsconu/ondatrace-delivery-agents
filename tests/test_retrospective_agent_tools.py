from pmo_agents.retrospective_agent.agent import RetrospectiveRunContext
from pmo_agents.retrospective_agent.tools import (
    fetch_latest_retrospective,
    fetch_project_for_retrospective,
    save_fallback_retrospective,
    save_retrospective,
)


def _project(conn, org_id, status="closed"):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, %s) RETURNING id",
        (org_id, "Test Project", status),
    ).fetchone()
    return str(row["id"])


def test_save_retrospective_persists_and_guards_against_double_save(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)

    result1 = save_retrospective(pg_conn, ctx, "Overview text", ["Lesson one", "Lesson two"])
    assert result1["saved"] is True

    result2 = save_retrospective(pg_conn, ctx, "Different overview", ["Different lesson"])
    assert "error" in result2

    row = pg_conn.execute(
        "SELECT overview, lessons_learned FROM project_retrospectives WHERE id = %s",
        (result1["retrospective_id"],),
    ).fetchone()
    assert row["overview"] == "Overview text"
    assert row["lessons_learned"] == ["Lesson one", "Lesson two"]

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM project_retrospectives WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1


def test_save_fallback_retrospective_produces_honest_unavailable_row(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)

    result = save_fallback_retrospective(pg_conn, ctx)
    assert result["saved"] is True

    row = pg_conn.execute(
        "SELECT overview, lessons_learned FROM project_retrospectives WHERE id = %s",
        (result["retrospective_id"],),
    ).fetchone()
    assert row["overview"] == "Retrospective narrative unavailable this run."
    assert row["lessons_learned"] == []


def test_fetch_latest_retrospective_returns_most_recent_of_multiple(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)
    result1 = save_retrospective(pg_conn, ctx, "First attempt", ["a"])
    # Both saves share one transaction's now() -- backdate the first explicitly so the "latest
    # wins" assertion doesn't depend on incidental tie-breaking (same technique used elsewhere in
    # this test suite, e.g. the digest agent's own period-end backdating).
    pg_conn.execute(
        "UPDATE project_retrospectives SET created_at = now() - interval '1 hour' WHERE id = %s",
        (result1["retrospective_id"],),
    )

    ctx2 = RetrospectiveRunContext(project_id=project_id, org_id=org_id)
    save_retrospective(pg_conn, ctx2, "Regenerated attempt", ["b"])

    latest = fetch_latest_retrospective(pg_conn, project_id)
    assert latest["overview"] == "Regenerated attempt"


def test_fetch_latest_retrospective_none_for_project_with_none(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    assert fetch_latest_retrospective(pg_conn, project_id) is None


def test_fetch_project_for_retrospective_none_for_bogus_id(pg_conn, org_id):
    assert fetch_project_for_retrospective(pg_conn, org_id, "00000000-0000-0000-0000-000000000000") is None


def test_fetch_project_for_retrospective_none_for_wrong_org(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    assert fetch_project_for_retrospective(pg_conn, other_org_id, project_id) is None
