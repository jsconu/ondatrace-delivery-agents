from pmo_agents.analytics.tools import (
    fetch_attention_review_summary,
    fetch_pilot_event_summary,
    record_pilot_event,
    set_analytics_opt_out,
)
from webapp import queries as webapp_queries
from webapp.auth import hash_password


def test_pilot_event_respects_user_analytics_opt_out(pg_conn, org_id):
    user = webapp_queries.create_user(
        pg_conn, "optout@example.com", hash_password("correcthorse"), [org_id]
    )
    set_analytics_opt_out(pg_conn, user["user_id"], True)

    def record_confirmed():
        record_pilot_event(
            pg_conn,
            org_id=org_id,
            user_id=user["user_id"],
            event_name="discovered_project_confirmed",
            entity_type="project",
            entity_id=None,
        )

    def event_count():
        return pg_conn.execute(
            "SELECT count(*) AS n FROM pilot_events WHERE user_id = %s", (user["user_id"],)
        ).fetchone()["n"]

    record_confirmed()
    assert event_count() == 0

    # Control: the same call records once the user opts back in, so the zero above is due
    # to the opt-out and not to some other early return in record_pilot_event.
    set_analytics_opt_out(pg_conn, user["user_id"], False)
    record_confirmed()
    assert event_count() == 1


def test_pilot_event_summary_counts_core_milestones(pg_conn, org_id):
    user = webapp_queries.create_user(
        pg_conn, "pilotmetrics@example.com", hash_password("correcthorse"), [org_id]
    )
    pg_conn.execute("UPDATE orgs SET is_pilot = true WHERE id = %s", (org_id,))

    record_pilot_event(
        pg_conn,
        org_id=org_id,
        user_id=user["user_id"],
        event_name="discovered_work_draft_created",
    )
    record_pilot_event(
        pg_conn,
        org_id=org_id,
        user_id=user["user_id"],
        event_name="attention_finding_reviewed",
        metadata={"status": "acknowledged"},
    )

    summary = fetch_pilot_event_summary(pg_conn, days=30)
    events = {row["event_name"]: row for row in summary["events"]}
    assert events["discovered_work_draft_created"]["event_count"] == 1
    assert events["attention_finding_reviewed"]["event_count"] == 1
    assert any(row["event_count"] == 2 for row in summary["pilot_orgs"])



def test_attention_review_summary_combines_usefulness_time_and_outcomes(pg_conn, org_id):
    import uuid

    user = webapp_queries.create_user(
        pg_conn, "attentionmetrics@example.com", hash_password("correcthorse"), [org_id]
    )
    uid = user["user_id"]
    for seconds in (30, 90, 2400, None):
        pg_conn.execute(
            "INSERT INTO page_views (user_id, org_id, path, duration_seconds) "
            "VALUES (%s, %s, %s, %s)",
            (uid, org_id, f"/orgs/{org_id}/today/items/finding/{uuid.uuid4()}", seconds),
        )
    pg_conn.execute(
        "INSERT INTO attention_feedback "
        "(org_id, user_id, item_type, item_id, attention_kind, usefulness) "
        "VALUES (%s, %s, 'finding', %s, 'cross_project', 1), "
        "(%s, %s, 'finding', %s, 'risk', -1)",
        (org_id, uid, str(uuid.uuid4()), org_id, uid, str(uuid.uuid4())),
    )
    record_pilot_event(
        pg_conn, org_id=org_id, user_id=uid, event_name="attention_finding_reviewed",
        metadata={"status": "resolved"},
    )
    record_pilot_event(
        pg_conn, org_id=org_id, user_id=uid, event_name="attention_finding_reviewed",
        metadata={"status": "dismissed"},
    )
    record_pilot_event(
        pg_conn, org_id=org_id, user_id=uid, event_name="attention_finding_reviewed",
        metadata={"status": "open", "undo": True},
    )

    summary = fetch_attention_review_summary(pg_conn, days=30)

    assert summary["measured_reviews"] == 2
    assert summary["median_review_seconds"] == 60
    assert summary["avg_review_seconds"] == 60
    assert summary["long_sessions_excluded"] == 1
    assert summary["unclosed_views"] == 1
    assert summary["feedback_total"] == 2
    assert summary["useful"] == summary["not_useful"] == 1
    assert summary["usefulness_rate"] == 0.5
    assert {row["status"]: row["event_count"] for row in summary["review_outcomes"]} == {
        "dismissed": 1, "resolved": 1
    }
