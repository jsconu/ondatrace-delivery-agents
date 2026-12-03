"""The weekly pilot report counts what happened this week and never includes source text or names."""

import json
from datetime import datetime, timedelta, timezone

from pmo_agents import pilot_report
from tests.fixtures.portfolio_fixtures import seed_project

NOW = datetime.now(timezone.utc)


def _finding(conn, org, project, headline, status="open"):
    return str(conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
        "affected_project_ids, evidence_refs, status) VALUES (%s, 'portfolio_insight', 'high', %s, 'x', %s::jsonb, "
        "'[]'::jsonb, %s) RETURNING id", (org, headline, json.dumps([project]), status)).fetchone()["id"])


def test_the_week_in_counts(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Vega", status="finalized")
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, created_at) VALUES "
                    "(%s, 'email', 'Secret board plan for Vega', %s)", (org_id, NOW - timedelta(days=5)))
    open_one = _finding(pg_conn, org_id, project, "Vega launch at risk from the audit")
    done = _finding(pg_conn, org_id, project, "Vega tester missing")
    wrong = _finding(pg_conn, org_id, project, "Vega budget mix-up")
    pg_conn.execute("UPDATE portfolio_findings SET status = 'resolved' WHERE id = %s", (done,))   # a review row
    pg_conn.execute("UPDATE portfolio_findings SET status = 'dismissed' WHERE id = %s", (wrong,))
    pg_conn.execute("INSERT INTO result_feedback (org_id, item_type, item_id, user_id, user_email, reason, headline) "
                    "VALUES (%s, 'finding', %s, %s, 'x@example.com', 'wrong', 'Vega budget mix-up')",
                    (org_id, wrong, member_id))
    pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, status) "
                    "VALUES (%s, %s, 'Keep the Dec 1 date', 'active')", (org_id, project))
    pg_conn.execute("INSERT INTO page_views (user_id, org_id, path) VALUES (%s, %s, '/today')", (member_id, org_id))

    r = pilot_report.weekly(pg_conn, org_id)
    assert r["items"]["new_findings"] == 3 and r["items"]["open_now"] == 1
    assert (r["items"]["completed"], r["items"]["dismissed"]) == (1, 1)
    assert r["items"]["acted_on_share"] == 0.5
    assert r["quality"]["reported_wrong"] == 1 and r["quality"]["wrong_rate"] == 0.33
    assert r["decisions_recorded"] == 1 and r["engagement"]["active_people"] == 1
    assert r["time_to_first_value"]["days"] is not None and r["time_to_first_value"]["days"] >= 4.9

    page = pilot_report.as_markdown(r)
    assert "Share acted on: 50%" in page and "Reported as wrong: 1 (33% of new items)" in page
    for private in ("Secret board plan", "Vega launch at risk", "Keep the Dec 1 date", "x@example.com"):
        assert private not in page and private not in json.dumps(r, default=str)


def test_an_empty_week_reads_plainly(pg_conn, org_id):
    page = pilot_report.as_markdown(pilot_report.weekly(pg_conn, org_id))
    assert "Days from first source to first useful item: none yet" in page
    assert "Share acted on: none handled yet" in page and "## Ask the sponsor" in page
