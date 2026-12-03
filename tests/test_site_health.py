from pmo_agents import site_health
from pmo_agents.config import settings


class FakeSender:
    configured = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body):
        self.sent.append((list(to), subject, body))


def _operator(conn):
    conn.execute("INSERT INTO users (email, password_hash, is_operator) VALUES ('ops@example.com', 'x', true)")


def _record(conn, result):
    import json
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, status, started_at, finished_at, result) "
        "VALUES ('site_health', 'global', 'succeeded', now(), now(), %s::jsonb)",
        (json.dumps(result),),
    )


def test_healthy_site_sends_nothing(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", "https://app.example.com")
    _operator(pg_conn)
    sender = FakeSender()
    result = site_health.check_and_alert(pg_conn, sender, http_get=lambda url: 200)
    assert result["problems"] == [] and sender.sent == []


def test_a_down_site_alerts_once_then_says_when_it_recovers(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", "https://app.example.com")
    _operator(pg_conn)
    sender = FakeSender()

    def down(url):
        raise ConnectionError("refused")

    first = site_health.check_and_alert(pg_conn, sender, http_get=down)
    assert first["alerted"] and sender.sent[0][:2] == (["ops@example.com"], "Ondatrace needs attention")
    _record(pg_conn, first)

    again = site_health.check_and_alert(pg_conn, sender, http_get=down)
    assert not again["alerted"] and len(sender.sent) == 1     # a problem that persists isn't re-sent
    _record(pg_conn, again)

    healed = site_health.check_and_alert(pg_conn, sender, http_get=lambda url: 200)
    assert healed["recovered"] and sender.sent[-1][1] == "Ondatrace is healthy again"


def test_waiting_database_changes_are_a_problem(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", None)
    pg_conn.execute("DELETE FROM schema_migrations WHERE filename = '074_two_factor_and_result_feedback.sql'")
    [problem] = site_health.find_problems(pg_conn)
    assert "074_two_factor_and_result_feedback.sql" in problem and "deploys will keep failing" in problem


def test_an_invalid_encryption_key_is_a_problem(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", None)
    monkeypatch.setattr(settings, "encryption_key", "only-22-characters-xx")
    [problem] = site_health.find_problems(pg_conn)
    assert "ENCRYPTION_KEY isn't a valid key" in problem
