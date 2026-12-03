import json
from urllib.parse import urlsplit


def test_set_up_a_meeting_redirects_only_to_the_persons_calendar(client, pg_conn, org_id):
    project = str(pg_conn.execute("INSERT INTO projects(org_id,project_name,status) VALUES(%s,'Portal','finalized') RETURNING id", (org_id,)).fetchone()["id"])
    finding = str(pg_conn.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,affected_project_ids) "
                                  "VALUES(%s,'outcome_follow_up','Check the date','Two dates differ',%s::jsonb) RETURNING id",
                                  (org_id, json.dumps([project]))).fetchone()["id"])
    page = client.get(f"/orgs/{org_id}/today/items/finding/{finding}")
    assert page.status_code == 200 and "Set up a meeting" in page.text and "Hi, could we take a quick look at the date" in page.text
    url = f"/orgs/{org_id}/attention/finding/{finding}/calendar-invite"
    data = {"provider": "google", "title": "Date check", "purpose": "Why", "invitees": "a@example.com"}
    response = client.post(url, data=data, follow_redirects=False)
    assert response.status_code == 303 and urlsplit(response.headers["location"]).hostname == "calendar.google.com"
    assert client.post(url, data={**data, "provider": "https://evil.example"}, follow_redirects=False).status_code == 400
