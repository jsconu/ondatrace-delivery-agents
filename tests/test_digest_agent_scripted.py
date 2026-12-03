from datetime import date, timedelta

import pytest

from pmo_agents.digest.agent import run_digest_generation
from pmo_agents.entitlements import EntitlementError, grant_entitlement
from tests.fixtures.email_fixtures import FakeEmailSender
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_status_report


def _seed_org_member(conn, org_id, email="member@example.com"):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (row["id"], org_id))
    return email


@pytest.fixture()
def digest_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "digest")
    return org_id


def _seed_risk(conn, project_id, first_detected_date, risk_key="r1", risk_description="A risk"):
    conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date) VALUES (%s, %s, %s, 'schedule', 'high', %s)",
        (project_id, risk_key, risk_description, first_detected_date),
    )


SAVE_SCRIPT = [
    tool_call_result([("c1", "save_digest", {"title": "Weekly Digest", "body": "Here's what changed."})]),
    text_result("Done."),
]


def test_first_ever_digest_bootstraps_lookback_window_per_period_type(pg_conn, digest_entitled_org_id):
    project_id = seed_project(pg_conn, digest_entitled_org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track", narrative_summary="Fine.")
    # A risk detected 3 days ago -- within the weekly (7-day) bootstrap window, but NOT the
    # daily (1-day) one. Proves the per-period-type lookback default is actually applied.
    _seed_risk(pg_conn, project_id, date.today() - timedelta(days=3))

    llm_daily = FakeLLMClient(list(SAVE_SCRIPT))
    run_digest_generation(pg_conn, digest_entitled_org_id, "daily", llm_client=llm_daily)
    daily_message = llm_daily.sent_messages_log[0][0]["content"]
    assert "New risk" not in daily_message

    llm_weekly = FakeLLMClient(list(SAVE_SCRIPT))
    run_digest_generation(pg_conn, digest_entitled_org_id, "weekly", llm_client=llm_weekly)
    weekly_message = llm_weekly.sent_messages_log[0][0]["content"]
    assert "New risk" in weekly_message


def test_second_digest_only_includes_data_since_first_digests_period_end(pg_conn, digest_entitled_org_id):
    project_id = seed_project(pg_conn, digest_entitled_org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track", narrative_summary="Fine.")
    _seed_risk(
        pg_conn, project_id, date.today() - timedelta(days=5),
        risk_key="old_risk", risk_description="The old risk",
    )

    llm1 = FakeLLMClient(list(SAVE_SCRIPT))
    result1 = run_digest_generation(pg_conn, digest_entitled_org_id, "weekly", llm_client=llm1)
    first_message = llm1.sent_messages_log[0][0]["content"]
    assert "The old risk" in first_message  # within weekly's 7-day bootstrap window

    # Simulate the first digest having actually run yesterday (directly adjusting its stored
    # period_end, the same "manipulate a fixture's timestamp to simulate elapsed time" technique
    # this test suite already uses elsewhere) -- two digests generated on the exact same moment
    # otherwise can't be distinguished at `notifications.period_end`'s date-only granularity.
    pg_conn.execute(
        "UPDATE notifications SET period_end = %s WHERE id = %s",
        (date.today() - timedelta(days=1), result1["notification_id"]),
    )
    _seed_risk(
        pg_conn, project_id, date.today(), risk_key="new_risk", risk_description="The new risk",
    )

    llm2 = FakeLLMClient(list(SAVE_SCRIPT))
    run_digest_generation(pg_conn, digest_entitled_org_id, "weekly", llm_client=llm2)
    second_message = llm2.sent_messages_log[0][0]["content"]
    assert "The old risk" not in second_message  # already covered by the first digest's period
    assert "The new risk" in second_message


def test_llm_save_digest_call_persists_notification(pg_conn, digest_entitled_org_id):
    project_id = seed_project(pg_conn, digest_entitled_org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="off_track", narrative_summary="Slipping.")

    llm = FakeLLMClient(list(SAVE_SCRIPT))
    result = run_digest_generation(pg_conn, digest_entitled_org_id, "daily", llm_client=llm)

    row = pg_conn.execute(
        "SELECT kind, period_type, title, body FROM notifications WHERE id = %s", (result["notification_id"],)
    ).fetchone()
    assert row["kind"] == "digest"
    assert row["period_type"] == "daily"
    assert row["title"] == "Weekly Digest"
    assert row["body"] == "Here's what changed."


def test_saved_digest_emails_org_members_the_exact_saved_text(pg_conn, digest_entitled_org_id):
    member_email = _seed_org_member(pg_conn, digest_entitled_org_id)
    project_id = seed_project(pg_conn, digest_entitled_org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="off_track", narrative_summary="Slipping.")

    llm = FakeLLMClient(list(SAVE_SCRIPT))
    fake_email = FakeEmailSender()
    run_digest_generation(pg_conn, digest_entitled_org_id, "daily", llm_client=llm, email_sender=fake_email)

    assert len(fake_email.sent) == 1
    to_addresses, subject, body = fake_email.sent[0]
    assert to_addresses == [member_email]
    assert subject == "Weekly Digest"
    assert body == "Here's what changed."


def test_fallback_save_when_model_never_calls_save_digest(pg_conn, digest_entitled_org_id):
    project_id = seed_project(pg_conn, digest_entitled_org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track", narrative_summary="Fine.")

    llm = FakeLLMClient([text_result("Looked at it, nothing to add.")])
    result = run_digest_generation(pg_conn, digest_entitled_org_id, "daily", llm_client=llm)

    assert result["notification_id"] is not None
    row = pg_conn.execute(
        "SELECT kind FROM notifications WHERE id = %s", (result["notification_id"],)
    ).fetchone()
    assert row["kind"] == "digest"
    count = pg_conn.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"]
    assert count == 1


def test_invalid_period_type_raises_before_any_llm_call(pg_conn, digest_entitled_org_id):
    class _RaisingLLM:
        def send(self, **kwargs):
            raise AssertionError("should never be called for an invalid period_type")

    with pytest.raises(ValueError):
        run_digest_generation(pg_conn, digest_entitled_org_id, "hourly", llm_client=_RaisingLLM())


def test_entitlement_gate_blocks_digest_when_not_granted(pg_conn, org_id):
    with pytest.raises(EntitlementError):
        run_digest_generation(pg_conn, org_id, "daily", llm_client=FakeLLMClient([text_result("x")]))
