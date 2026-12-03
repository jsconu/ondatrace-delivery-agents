import json
from datetime import datetime, timedelta, timezone

from tests.fixtures.portfolio_fixtures import seed_project


def test_today_folds_quiet_findings_into_their_own_list(client, pg_conn, org_id):
    project = seed_project(pg_conn, org_id, "Vega", status="finalized")
    old = datetime.now(timezone.utc) - timedelta(days=5)
    mid = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, occurred_at) VALUES (%s, 'slack', 'x', %s) "
                              "RETURNING id", (org_id, old)).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, affected_project_ids, "
        "evidence_refs, first_observed_at) VALUES (%s, 'portfolio_insight', 'low', 'Thin slack before review', 'x', "
        "%s::jsonb, %s::jsonb, %s)", (org_id, json.dumps([project]), json.dumps([{"inbox_message_id": mid}]), old))
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Quiet for a while (1)" in page and "Thin slack before review" in page
    assert "Nothing needs attention yet" in page or "0 things" not in page
