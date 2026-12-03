import pytest
from fastapi.testclient import TestClient

from pmo_agents.analytics.tools import record_page_view
from pmo_agents.entitlements import grant_entitlement
from webapp.auth import get_current_user
from webapp.deps import get_db, get_stripe_client
from webapp.main import app


@pytest.fixture()
def operator_client(pg_conn, test_user, fake_stripe_client):
    """Mirrors test_feedback_routes.py's own operator_client exactly -- the overridden
    get_current_user carries is_operator=True, which require_operator reads straight off the
    dict, same as the real DB-backed SELECT would."""
    operator_user = {**test_user, "is_operator": True}

    def _override_get_db():
        yield pg_conn

    def _override_get_current_user():
        return operator_user

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_non_operator_gets_403(client):
    resp = client.get("/admin/analytics")
    assert resp.status_code == 403


def test_operator_sees_real_usage_demographics_and_billing(operator_client, pg_conn, test_user, org_id):
    record_page_view(pg_conn, test_user["id"], f"/orgs/{org_id}/today")
    grant_entitlement(pg_conn, org_id, "status")

    resp = operator_client.get("/admin/analytics")
    assert resp.status_code == 200
    assert f"/orgs/{org_id}/today" in resp.text
    assert "Test Org" in resp.text


def test_page_views_empty_state_renders_without_crashing(operator_client):
    """No page_views rows at all yet -- the usage section must render its muted empty-state
    message, not crash on a missing key or a division."""
    resp = operator_client.get("/admin/analytics")
    assert resp.status_code == 200
    assert "No page views recorded yet." in resp.text



def test_operator_sees_attention_usefulness_and_review_effort(operator_client, pg_conn, test_user, org_id):
    import uuid

    pg_conn.execute(
        "INSERT INTO page_views (user_id, org_id, path, duration_seconds) VALUES (%s, %s, %s, 45)",
        (test_user["id"], org_id, f"/orgs/{org_id}/today/items/finding/{uuid.uuid4()}"),
    )
    pg_conn.execute(
        "INSERT INTO attention_feedback "
        "(org_id, user_id, item_type, item_id, attention_kind, usefulness) "
        "VALUES (%s, %s, 'finding', %s, 'risk', 1)",
        (org_id, test_user["id"], str(uuid.uuid4())),
    )

    resp = operator_client.get("/admin/analytics")

    assert resp.status_code == 200
    assert "Attention usefulness" in resp.text
    assert "100%" in resp.text
    assert "45s" in resp.text



def test_operator_sees_work_signal_classifier_reuse_efficiency(
    operator_client, pg_conn, org_id,
):
    import json

    pg_conn.execute(
        """INSERT INTO job_runs
           (job_name, scope_key, org_id, status, started_at, finished_at, result)
           VALUES ('signal_scan', %s, %s, 'succeeded', now(), now(), %s::jsonb)""",
        (
            org_id, org_id,
            json.dumps({
                "messages_scanned": 10,
                "classifications_reused": 4,
                "ai_classifications": 6,
                "messages_deferred_for_ai_limit": 2,
                "llm": {"calls": 6},
            }),
        ),
    )

    resp = operator_client.get("/admin/analytics")

    assert resp.status_code == 200
    assert "Work Signal AI efficiency" in resp.text
    assert "4" in resp.text
    assert "classifier calls avoided" in resp.text
    assert "40%" in resp.text
    assert "6 fresh AI classifications" in resp.text


def test_lite_funnel_counts_each_step_without_naming_anyone(operator_client, pg_conn, org_id):
    from pmo_agents.billing.lite_store import create_lite_plan
    from pmo_agents.analytics.tools import fetch_lite_funnel
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert [s["count"] for s in fetch_lite_funnel(pg_conn)["steps"]] == [0, 0, 0, 0, 0]
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute("INSERT INTO lite_evidence_monthly_usage (org_id, month_start, submission_count) "
                    "VALUES (%s, date_trunc('month', now())::date, 2)", (org_id,))
    pg_conn.execute("UPDATE orgs SET stripe_customer_id='cus_funnel' WHERE id=%s", (org_id,))
    assert [s["count"] for s in fetch_lite_funnel(pg_conn)["steps"]] == [1, 0, 1, 1, 0]
    for paid in ("solo", "team"):
        pg_conn.execute("UPDATE org_account_plans SET plan=%s WHERE org_id=%s", (paid, org_id))
        assert [s["count"] for s in fetch_lite_funnel(pg_conn)["steps"]] == [1, 0, 1, 1, 1]
    page = operator_client.get("/admin/analytics")
    assert page.status_code == 200 and "Upgraded to Solo or Team" in page.text


def test_finding_quality_shows_a_false_alarm_rate_per_kind(operator_client, pg_conn, test_user, org_id):
    import uuid
    from pmo_agents.analytics.tools import fetch_finding_quality
    assert fetch_finding_quality(pg_conn) == []
    for useful in (1, -1, -1):
        pg_conn.execute("INSERT INTO attention_feedback (org_id, user_id, item_type, item_id, attention_kind, usefulness) "
                        "VALUES (%s, %s, 'finding', %s, 'insight', %s)", (org_id, test_user["id"], str(uuid.uuid4()), useful))
    pg_conn.execute("INSERT INTO result_feedback (org_id, item_type, item_id, user_id, user_email, reason) "
                    "VALUES (%s, 'finding', %s, %s, 'a@b.c', 'wrong')", (org_id, str(uuid.uuid4()), test_user["id"]))
    rows = {r["kind"]: r for r in fetch_finding_quality(pg_conn)}
    assert (rows["insight"]["useful"], rows["insight"]["not_useful"], rows["insight"]["false_alarm_rate"]) == (1, 2, 67)
    assert rows["unknown"]["wrong"] == 1
    page = operator_client.get("/admin/analytics")
    assert page.status_code == 200 and "Finding quality" in page.text and "67%" in page.text


def test_owner_dashboard_counts_people_and_accounts_by_status(operator_client, pg_conn, test_user, org_id):
    from pmo_agents.analytics import owner_dashboard
    from pmo_agents.billing.lite_store import create_lite_plan
    status = lambda: {s["key"]: s["count"] for s in owner_dashboard.totals(pg_conn)["account_statuses"]}
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, is_pilot=false, stripe_customer_id=NULL, stripe_subscription_id=NULL, "
                    "invoice_subscription_id=NULL WHERE id=%s", (org_id,))
    before = status()
    assert create_lite_plan(pg_conn, org_id)
    assert status()["lite"] == before["lite"] + 1 and status()["none"] == before["none"] - 1
    pg_conn.execute("UPDATE orgs SET stripe_subscription_id='sub_dash' WHERE id=%s", (org_id,))
    # A cancelled account keeps its old subscription ID. It is still Lite.
    assert status()["lite"] == before["lite"] + 1 and status()["subscribed"] == before["subscribed"]
    pg_conn.execute("UPDATE org_account_plans SET plan='solo' WHERE org_id=%s", (org_id,))
    assert status()["solo"] == before["solo"] + 1 and status()["lite"] == before["lite"]
    assert status()["subscribed"] == before["subscribed"]
    pg_conn.execute("UPDATE org_account_plans SET plan='team' WHERE org_id=%s", (org_id,))
    assert status()["subscribed"] == before["subscribed"] + 1 and status()["solo"] == before["solo"]
    totals = owner_dashboard.totals(pg_conn)
    assert totals["people"]["total"] >= 1 and sum(s["count"] for s in totals["account_statuses"]) == totals["accounts"]["total"]
    page = operator_client.get("/admin")
    assert page.status_code == 200 and "Owner dashboard" in page.text and "/admin/support" in page.text


def test_owner_dashboard_is_operator_only(client):
    assert client.get("/admin").status_code == 403
