from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from pmo_agents import support_cases, support_notifications

NOW = datetime(2026, 11, 6, 23, tzinfo=timezone.utc)


class Sender:
    configured = True

    def __init__(self, accepted=True):
        self.accepted = accepted
        self.messages = []

    def send(self, to, subject, body):
        self.messages.append((to, subject, body))
        return self.accepted


def create(pg_conn, org_id, member_id):
    return support_cases.create_case(
        pg_conn, org_id, member_id, "Private summary", "Private details", str(uuid4()), now=NOW
    )


def test_receipt_is_idempotent_and_does_not_satisfy_human_clock(pg_conn, org_id, member_id):
    c = create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    assert support_notifications.queue(pg_conn, now=NOW) == 1
    assert support_notifications.queue(pg_conn, now=NOW) == 0
    sender = Sender()
    assert (
        support_notifications.dispatch(
            pg_conn, sender, base_url="https://app.example.com", now=NOW
        )["sent"]
        == 1
    )
    assert support_notifications.dispatch(pg_conn, sender, now=NOW)["sent"] == 0
    current = support_cases.get_mine(pg_conn, org_id, member_id, str(c["id"]))
    assert current["first_human_response_at"] is None
    assert current["first_response_due_at"] == NOW + timedelta(hours=24)
    body = sender.messages[0][2]
    assert "Private details" not in body and "Private summary" not in body
    assert f"/support/cases/{org_id}/{c['id']}" in body


def test_unverified_or_revoked_contact_does_not_receive_case_notice(pg_conn, org_id, member_id):
    create(pg_conn, org_id, member_id)
    support_notifications.queue(pg_conn, now=NOW)
    sender = Sender()
    assert support_notifications.dispatch(pg_conn, sender, now=NOW)["unverified"] == 1
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, member_id))
    assert (
        support_notifications.dispatch(pg_conn, sender, now=NOW + timedelta(hours=1))["cancelled"]
        == 1
    )
    assert sender.messages == []


def test_failed_send_retries_without_recording_acceptance(pg_conn, org_id, member_id):
    create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    support_notifications.queue(pg_conn, now=NOW)
    sender = Sender(False)
    assert support_notifications.dispatch(pg_conn, sender, now=NOW)["failed"] == 1
    sender.accepted = True
    assert (
        support_notifications.dispatch(pg_conn, sender, now=NOW + timedelta(minutes=1))["sent"] == 0
    )
    assert (
        support_notifications.dispatch(pg_conn, sender, now=NOW + timedelta(minutes=3))["sent"] == 1
    )


@pytest.mark.parametrize("base_url", ["javascript:alert(1)", "https://[broken", "https://app.example.com:bad"])
def test_customer_notification_does_not_include_unsafe_base_url(pg_conn, org_id, member_id, base_url):
    create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    support_notifications.queue(pg_conn, now=NOW)
    sender = Sender()
    support_notifications.dispatch(pg_conn, sender, base_url=base_url, now=NOW)
    assert base_url not in sender.messages[0][2]
    assert "Sign in to Ondatrace" in sender.messages[0][2]


def test_case_link_drops_base_query_and_fragment(pg_conn, org_id, member_id):
    c = create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    support_notifications.queue(pg_conn, now=NOW)
    sender = Sender()
    support_notifications.dispatch(pg_conn,sender,base_url="https://app.example.com/?setup=old#section",now=NOW)
    body = sender.messages[0][2]
    assert f"https://app.example.com/support/cases/{org_id}/{c['id']}" in body
    assert "setup=old" not in body and "#section" not in body


def test_delayed_receipts_describe_current_resolved_state(pg_conn, org_id, member_id):
    c = create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    support_notifications.queue(pg_conn, now=NOW)
    support_cases.resolve_case(pg_conn, org_id, member_id, str(c["id"]), str(uuid4()), now=NOW+timedelta(minutes=1))
    sender = Sender()
    support_notifications.dispatch(pg_conn, sender, now=NOW+timedelta(hours=2))
    assert "marked this case resolved" in sender.messages[0][2]
    assert "current human reply deadline" not in sender.messages[0][2]


def test_receipt_after_human_reply_names_next_update_without_restarting_clock(pg_conn, org_id, member_id):
    c = create(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (NOW, member_id))
    operator = str(pg_conn.execute("INSERT INTO users(email,password_hash,is_operator) "
        "VALUES ('receipt-operator@example.com','x',true) RETURNING id").fetchone()["id"])
    support_cases.record_human_response(pg_conn,str(c["id"]),operator,"Response already sent.","external:1",
        NOW+timedelta(minutes=1),NOW+timedelta(hours=4),str(uuid4()),now=NOW+timedelta(minutes=2))
    support_notifications.queue(pg_conn, now=NOW)
    sender = Sender()
    support_notifications.dispatch(pg_conn, sender, now=NOW+timedelta(hours=2))
    assert len(sender.messages) == 2
    for _,_,text in sender.messages:
        assert "next promised update" in text
        assert "current human reply deadline" not in text
    current = support_cases.get_mine(pg_conn,org_id,member_id,str(c["id"]))
    assert current["needs_reply_since"] is None and current["first_human_response_at"] == NOW+timedelta(minutes=1)
