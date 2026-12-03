from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pmo_agents import support_cases as support

NOW = datetime(2026, 11, 6, 23, 30, tzinfo=timezone.utc)


def case(pg_conn, org_id, member_id, **kw):
    return support.create_case(
        pg_conn,
        org_id,
        member_id,
        "Blocked report",
        "No patient details.",
        str(uuid4()),
        now=NOW,
        **kw
    )


def operator(pg_conn):
    return str(pg_conn.execute("""INSERT INTO users(email,password_hash,is_operator)
        VALUES ('support-operator@example.com','x',true) RETURNING id""").fetchone()["id"])


def respond(pg_conn, c, operator_id, **kw):
    support.record_human_response(
        pg_conn,
        str(c["id"]),
        operator_id,
        "I checked the error. Next step is a source reconnect.",
        "external-helpdesk:123",
        NOW + timedelta(minutes=1),
        NOW + timedelta(hours=3),
        str(uuid4()),
        now=NOW + timedelta(minutes=2),
        **kw
    )


def stage_case(priority="normal", **kw):
    return dict(
        needs_reply_since=NOW, priority=priority, next_update_at=None, resolved_at=None, **kw
    )


def test_stages_coalesce_missed_reminders():
    assert support.stages_due(stage_case(), NOW) == [("received", "primary")]
    assert set(support.stages_due(stage_case(), NOW + timedelta(hours=24))) == {
        ("breach", "primary"),
        ("breach", "backup"),
    }
    assert ("received", "backup") in support.stages_due(stage_case("critical"), NOW)
    assert ("blocked", "backup") in support.stages_due(
        stage_case("blocked"), NOW + timedelta(hours=2)
    )


def test_breaches_repeat_in_bounded_windows_and_stop_after_response():
    current = stage_case()
    assert set(support.stages_due(current, NOW + timedelta(hours=28))) == {
        ("breach:1", "primary"), ("breach:1", "backup")}
    assert support.stages_due(current, NOW + timedelta(hours=31)) == support.stages_due(current, NOW + timedelta(hours=28))
    assert set(support.stages_due(current, NOW + timedelta(hours=72))) == {
        ("breach:12", "primary"), ("breach:12", "backup")}
    current["needs_reply_since"] = None
    assert support.stages_due(current, NOW + timedelta(hours=72)) == []


def test_missed_promised_updates_reach_backup_and_repeat_until_resolved():
    current = stage_case()
    current.update(needs_reply_since=None, next_update_at=NOW)
    initial = support.stages_due(current, NOW)
    assert [recipient for _, recipient in initial] == ["primary"]
    assert {recipient for _, recipient in support.stages_due(current, NOW + timedelta(hours=1))} == {"primary", "backup"}
    later = support.stages_due(current, NOW + timedelta(hours=4))
    assert later[0][0] != initial[0][0]
    current["resolved_at"] = NOW + timedelta(hours=4)
    assert support.stages_due(current, NOW + timedelta(hours=5)) == []


def test_deadline_uses_elapsed_hours_through_weekend_and_dst():
    start = datetime(2026, 10, 31, 18, tzinfo=ZoneInfo("America/Denver"))
    due = support._now(start) + timedelta(hours=24)
    assert (due - support._now(start)).total_seconds() == 86400
    assert due.astimezone(ZoneInfo("America/Denver")).hour == 17


def test_naive_clock_is_rejected():
    with pytest.raises(ValueError):
        support._now(datetime(2026, 11, 5))


def test_creation_retry_preserves_deadline_and_event(pg_conn, org_id, member_id):
    key = str(uuid4())
    first = support.create_case(pg_conn, org_id, member_id, "Help", "Need a report", key, now=NOW)
    retry = support.create_case(
        pg_conn, org_id, member_id, "Help", "Need a report", key, now=NOW + timedelta(hours=8)
    )
    assert retry["id"] == first["id"]
    assert retry["first_response_due_at"] == NOW + timedelta(hours=24)
    assert len(support.events(pg_conn, str(first["id"]))) == 1
    with pytest.raises(ValueError):
        support.create_case(pg_conn, org_id, member_id, "Different", "Need a report", key, now=NOW)


def test_member_access_is_current_and_reporter_only(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    outsider = str(
        pg_conn.execute(
            "INSERT INTO users(email,password_hash) VALUES ('outsider-support@example.com','x') RETURNING id"
        ).fetchone()["id"]
    )
    assert support.get_mine(pg_conn, org_id, outsider, str(c["id"])) is None
    with pytest.raises(PermissionError):
        support.create_case(pg_conn, org_id, outsider, "Help", "Unknown", str(uuid4()))
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, member_id))
    assert support.get_mine(pg_conn, org_id, member_id, str(c["id"])) is None
    assert support.list_mine(pg_conn, member_id) == []


def test_customer_details_and_duplicate_replies_never_reset_pending_clock(
    pg_conn, org_id, member_id
):
    c = case(pg_conn, org_id, member_id)
    key = str(uuid4())
    for hours in (5, 6):
        support.customer_reply(
            pg_conn,
            org_id,
            member_id,
            str(c["id"]),
            "More detail",
            key,
            now=NOW + timedelta(hours=hours),
        )
    current = support.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["response_cycle"] == 1
    assert current["response_due_at"] == c["first_response_due_at"]
    assert len(support.events(pg_conn, str(c["id"]))) == 2


def test_human_response_needs_operator_and_delivery_reference(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    with pytest.raises(PermissionError):
        respond(pg_conn, c, member_id)
    op = operator(pg_conn)
    respond(pg_conn, c, op)
    current = support.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["needs_reply_since"] is None
    assert current["first_human_response_at"] == NOW + timedelta(minutes=1)
    assert "delivery_reference" not in support.events(pg_conn, str(c["id"]))[-1]
    assert (
        support.events(pg_conn, str(c["id"]), include_delivery=True)[-1]["delivery_reference"]
        == "external-helpdesk:123"
    )
    support.customer_reply(
        pg_conn,
        org_id,
        member_id,
        str(c["id"]),
        "Still failing",
        str(uuid4()),
        now=NOW + timedelta(hours=2),
    )
    current = support.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["response_cycle"] == 2
    assert current["response_due_at"] == NOW + timedelta(hours=26)
    assert current["first_response_due_at"] == NOW + timedelta(hours=24)


class Sender:
    configured = True

    def __init__(self, succeeds=True):
        self.succeeds = succeeds
        self.messages = []

    def send(self, recipients, subject, body):
        self.messages.append((recipients, subject, body))
        return self.succeeds


def test_breach_reminders_are_durable_deduplicated_and_cancel_after_resolution(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    recipients = {"primary":"primary@example.com","backup":"backup@example.com"}
    sender = Sender()
    late = NOW + timedelta(hours=28)
    assert support.queue_alerts(pg_conn, now=late) == 2
    assert support.send_alerts(pg_conn, sender, recipients, now=late)["sent"] == 2
    assert support.queue_alerts(pg_conn, now=late+timedelta(hours=3)) == 0
    assert support.queue_alerts(pg_conn, now=late+timedelta(hours=4)) == 2
    support.resolve_case(pg_conn,org_id,member_id,str(c["id"]),str(uuid4()),now=late+timedelta(hours=4))
    assert support.send_alerts(pg_conn,sender,recipients,now=late+timedelta(hours=4))["cancelled"] == 2
    assert len(sender.messages) == 2


def test_outbox_retries_sends_once_and_omits_customer_text(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    assert support.queue_alerts(pg_conn, now=NOW) == 1
    assert support.queue_alerts(pg_conn, now=NOW) == 0
    sender = Sender(False)
    recipients = {"primary": "responder@example.com"}
    assert support.send_alerts(pg_conn, sender, recipients, now=NOW)["failed"] == 1
    assert (
        support.send_alerts(pg_conn, sender, recipients, now=NOW + timedelta(minutes=1))["sent"]
        == 0
    )
    sender.succeeds = True
    assert (
        support.send_alerts(pg_conn, sender, recipients, now=NOW + timedelta(minutes=3))["sent"]
        == 1
    )
    assert (
        support.send_alerts(pg_conn, sender, recipients, now=NOW + timedelta(minutes=4))["sent"]
        == 0
    )
    assert all(
        c["description"] not in body and c["summary"] not in subject
        for _, subject, body in sender.messages
    )


def test_human_reply_cancels_queued_escalations_and_next_update_is_tracked(
    pg_conn, org_id, member_id
):
    c = case(pg_conn, org_id, member_id)
    support.queue_alerts(pg_conn, now=NOW)
    respond(pg_conn, c, operator(pg_conn))
    sender = Sender()
    assert (
        support.send_alerts(
            pg_conn, sender, {"primary": "responder@example.com"}, now=NOW + timedelta(minutes=3)
        )["cancelled"]
        == 1
    )
    assert sender.messages == []
    assert support.queue_alerts(pg_conn, now=NOW + timedelta(hours=3)) == 1


def test_resolution_requires_explicit_reporter_and_reopens_on_new_reply(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    support.resolve_case(
        pg_conn, org_id, member_id, str(c["id"]), str(uuid4()), now=NOW + timedelta(hours=1)
    )
    assert support.queue_alerts(pg_conn, now=NOW + timedelta(hours=25)) == 0
    support.customer_reply(
        pg_conn,
        org_id,
        member_id,
        str(c["id"]),
        "Problem returned",
        str(uuid4()),
        now=NOW + timedelta(hours=26),
    )
    current = support.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["resolved_at"] is None
    assert current["response_due_at"] == NOW + timedelta(hours=50)


def test_critical_report_cannot_hide_its_alerts_by_self_closing(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id, priority="critical")
    with pytest.raises(ValueError):
        support.resolve_case(pg_conn, org_id, member_id, str(c["id"]), str(uuid4()), now=NOW)
    assert support.queue_alerts(pg_conn, now=NOW) == 2


def test_possible_incident_needs_operator_clearance_then_reporter_confirmation(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id, priority="critical")
    op = operator(pg_conn)
    respond(pg_conn,c,op)
    with pytest.raises(ValueError, match="human review"):
        support.resolve_case(pg_conn,org_id,member_id,str(c["id"]),str(uuid4()),now=NOW+timedelta(minutes=3))
    key = str(uuid4())
    args = (pg_conn,str(c["id"]),op,"Reviewed the incident; verified the remediation.","incident:review-1",
            NOW+timedelta(minutes=4),NOW+timedelta(hours=4),key)
    support.record_human_response(*args,allow_resolution=True,now=NOW+timedelta(minutes=5))
    support.record_human_response(*args,allow_resolution=True,now=NOW+timedelta(minutes=6))
    with pytest.raises(ValueError, match="already used"):
        support.record_human_response(*args,allow_resolution=False,now=NOW+timedelta(minutes=6))
    current = support.get_mine(pg_conn,org_id,member_id,str(c["id"]))
    assert current["reporter_can_resolve"] is True and current["resolved_at"] is None
    assert support.events(pg_conn,str(c["id"]))[-1]["resolution_reviewed"] is True
    support.resolve_case(pg_conn,org_id,member_id,str(c["id"]),str(uuid4()),now=NOW+timedelta(minutes=7))
    support.customer_reply(pg_conn,org_id,member_id,str(c["id"]),"The issue returned",str(uuid4()),now=NOW+timedelta(minutes=8))
    current = support.get_mine(pg_conn,org_id,member_id,str(c["id"]))
    assert current["resolved_at"] is None and current["reporter_can_resolve"] is False
    with pytest.raises(ValueError, match="human review"):
        support.resolve_case(pg_conn,org_id,member_id,str(c["id"]),str(uuid4()),now=NOW+timedelta(minutes=9))


def test_incident_clearance_never_covers_a_customer_update_after_external_send(pg_conn, org_id, member_id):
    c = case(pg_conn,org_id,member_id,priority="critical")
    support.customer_reply(pg_conn,org_id,member_id,str(c["id"]),"New incident detail",str(uuid4()),now=NOW+timedelta(minutes=5))
    support.record_human_response(pg_conn,str(c["id"]),operator(pg_conn),"Reviewed earlier details.","incident:old-send",
        NOW+timedelta(minutes=1),NOW+timedelta(hours=4),str(uuid4()),allow_resolution=True,now=NOW+timedelta(minutes=10))
    current = support.get_mine(pg_conn,org_id,member_id,str(c["id"]))
    assert current["reporter_can_resolve"] is False and current["needs_reply_since"] == NOW+timedelta(minutes=5)


def test_historical_operator_response_cannot_override_newer_review(pg_conn, org_id, member_id):
    c = case(pg_conn,org_id,member_id,priority="critical")
    op = operator(pg_conn)
    support.record_human_response(pg_conn,str(c["id"]),op,"More investigation is needed.","incident:new",
        NOW+timedelta(minutes=5),NOW+timedelta(hours=4),str(uuid4()),now=NOW+timedelta(minutes=6))
    with pytest.raises(ValueError, match="later is already recorded"):
        support.record_human_response(pg_conn,str(c["id"]),op,"Older review.","incident:older",
            NOW+timedelta(minutes=1),NOW+timedelta(hours=3),str(uuid4()),allow_resolution=True,now=NOW+timedelta(minutes=7))
    current = support.get_mine(pg_conn,org_id,member_id,str(c["id"]))
    assert current["reporter_can_resolve"] is False and current["next_update_at"] == NOW+timedelta(hours=4)


def test_missing_configuration_does_not_mark_sent(pg_conn, org_id, member_id):
    case(pg_conn, org_id, member_id)
    support.queue_alerts(pg_conn, now=NOW)
    assert support.send_alerts(pg_conn, Sender(), {}, now=NOW)["unconfigured"] == 1
    row = pg_conn.execute("SELECT sent_at,last_error FROM support_case_alerts").fetchone()
    assert row["sent_at"] is None
    assert row["last_error"] == "missing_configuration"


def test_late_response_record_preserves_a_new_customer_reply(pg_conn, org_id, member_id):
    c = case(pg_conn, org_id, member_id)
    support.customer_reply(
        pg_conn,
        org_id,
        member_id,
        str(c["id"]),
        "New detail after the external send",
        str(uuid4()),
        now=NOW + timedelta(minutes=5),
    )
    support.record_human_response(
        pg_conn,
        str(c["id"]),
        operator(pg_conn),
        "Sent an earlier response",
        "delivery:late-record",
        NOW + timedelta(minutes=1),
        NOW + timedelta(hours=4),
        str(uuid4()),
        now=NOW + timedelta(minutes=10),
    )
    current = support.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["first_human_response_at"] == NOW + timedelta(minutes=1)
    assert current["needs_reply_since"] == NOW + timedelta(minutes=5)
    assert current["response_due_at"] == NOW + timedelta(hours=24, minutes=5)
