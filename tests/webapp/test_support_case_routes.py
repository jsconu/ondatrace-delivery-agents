from uuid import uuid4

from pmo_agents import support_cases


def test_case_submission_retry_and_reporter_view(client, org_id, pg_conn):
    key = str(uuid4())
    data = {
        "org_id": org_id,
        "request_id": key,
        "summary": "Cannot open report",
        "description": "A safe product description",
        "priority": "normal",
    }
    first = client.post("/support/cases", data=data)
    second = client.post("/support/cases", data=data)
    assert first.status_code == second.status_code == 200
    assert "First response due" in first.text
    assert pg_conn.execute("SELECT count(*) AS n FROM support_cases").fetchone()["n"] == 1


def test_other_reporters_case_is_hidden(client, pg_conn, org_id, member_id):
    c = support_cases.create_case(
        pg_conn, org_id, member_id, "My private issue", "Only my case", str(uuid4())
    )
    response = client.get(f"/support/cases/{org_id}/{c['id']}")
    assert response.status_code == 404
    assert "Only my case" not in response.text


def test_customer_cannot_record_operator_response(client, pg_conn, org_id, member_id):
    c = support_cases.create_case(
        pg_conn, org_id, member_id, "Need help", "Only my case", str(uuid4())
    )
    assert client.get("/admin/support").status_code == 403
    response = client.post(
        f"/admin/support/{c['id']}/record-response",
        data={
            "request_id": str(uuid4()),
            "body": "Pretend response",
            "delivery_reference": "none",
            "sent_at": "2026-11-05T10:00:00+00:00",
            "next_update_at": "2027-11-05T10:00:00+00:00",
        },
    )
    assert response.status_code == 403


def test_support_does_not_require_active_billing(client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false,is_pilot=false WHERE id=%s", (org_id,))
    assert client.get("/support/cases").status_code == 200


def test_operator_queue_and_recorded_response(client, pg_conn, test_user, org_id):
    from datetime import datetime, timedelta, timezone
    from webapp.auth import require_operator
    from webapp.main import app

    c = support_cases.create_case(
        pg_conn, org_id, test_user["id"], "Review blocked", "Safe report", str(uuid4())
    )
    pg_conn.execute("UPDATE users SET is_operator=true WHERE id=%s", (test_user["id"],))
    app.dependency_overrides[require_operator] = lambda: test_user
    try:
        queue = client.get("/admin/support")
        assert queue.status_code == 200
        assert "Review blocked" in queue.text
        now = datetime.now(timezone.utc)
        response = client.post(
            f"/admin/support/{c['id']}/record-response",
            data={
                "request_id": str(uuid4()),
                "body": "I checked it; reconnect the approved source.",
                "delivery_reference": "helpdesk:response-1",
                "sent_at": now.isoformat(),
                "next_update_at": (now + timedelta(hours=2)).isoformat(),
            },
        )
        assert response.status_code == 200
        assert "helpdesk:response-1" in response.text
        customer_view = client.get(f"/support/cases/{org_id}/{c['id']}")
        assert "helpdesk:response-1" not in customer_view.text
    finally:
        app.dependency_overrides.pop(require_operator, None)


def test_incident_review_form_unlocks_only_reporter_confirmation(client, pg_conn, test_user, org_id):
    from datetime import datetime, timedelta, timezone
    from webapp.auth import require_operator
    from webapp.main import app

    c = support_cases.create_case(pg_conn,org_id,test_user["id"],"Possible exposure","Safe description",
                                  str(uuid4()),priority="critical")
    link = f"/support/cases/{org_id}/{c['id']}"
    assert "I confirm this issue is resolved" not in client.get(link).text
    blocked = client.post(link+"/resolve",data={"request_id":str(uuid4()),"allow_resolution":"true"})
    assert blocked.status_code == 400
    pg_conn.execute("UPDATE users SET is_operator=true WHERE id=%s", (test_user["id"],))
    app.dependency_overrides[require_operator] = lambda: test_user
    try:
        now = datetime.now(timezone.utc)
        response = client.post(f"/admin/support/{c['id']}/record-response", data={
            "request_id":str(uuid4()),"body":"Reviewed the possible incident and remediation.",
            "delivery_reference":"incident:verified-1","sent_at":now.isoformat(),
            "next_update_at":(now+timedelta(hours=2)).isoformat(),"allow_resolution":"true"})
        assert response.status_code == 200
    finally:
        app.dependency_overrides.pop(require_operator,None)
    page = client.get(link)
    assert "allowed reporter confirmation" in page.text
    assert "I confirm this issue is resolved" in page.text
    assert support_cases.get_mine(pg_conn,org_id,test_user["id"],str(c["id"]))["resolved_at"] is None
    response = client.post(link+"/resolve",data={"request_id":str(uuid4())})
    assert response.status_code == 200
    assert support_cases.get_mine(pg_conn,org_id,test_user["id"],str(c["id"]))["resolved_at"] is not None
