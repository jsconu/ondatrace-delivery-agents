from types import SimpleNamespace

import pytest

from pmo_agents.billing.lite_store import create_lite_plan
from pmo_agents.config import settings
from pmo_agents.worker.jobs import _lite_signup_scopes, _run_lite_signup_notice


def test_first_lite_activation_queues_one_operator_email_and_retries_failed_delivery(pg_conn, org_id, monkeypatch):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false WHERE id=%s", (org_id,))
    pg_conn.execute("INSERT INTO users (email, password_hash, is_operator) VALUES ('founder@example.test','x',true)")
    monkeypatch.setattr(settings, "app_base_url", "https://alerts.example.test")
    monkeypatch.setattr(settings, "lite_signup_notify_email", "")
    assert create_lite_plan(pg_conn, org_id)
    assert not create_lite_plan(pg_conn, org_id)
    scope, = [s for s in _lite_signup_scopes(pg_conn) if s.org_id == org_id]
    messages = []
    class Mail:
        configured = True
        accepted = False
        def send(self, recipients, title, body):
            messages.append((recipients, title, body))
            return self.accepted
    ctx = SimpleNamespace(email_sender=Mail())
    with pytest.raises(RuntimeError, match="not accepted"), pg_conn.transaction():
        _run_lite_signup_notice(pg_conn, scope, ctx)
    ctx.email_sender.accepted = True
    assert _run_lite_signup_notice(pg_conn, scope, ctx) == {"sent": True}
    assert _run_lite_signup_notice(pg_conn, scope, ctx) == {"sent": False}
    assert len(messages) == 2
    recipients, subject, body = messages[-1]
    assert recipients == ["founder@example.test"] and subject == "New Ondatrace Lite signup"
    assert f"https://alerts.example.test/admin/customers/accounts/{org_id}" in body
