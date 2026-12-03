"""Without the Slack app's credentials the connect buttons must say so, not send people to Slack's error page."""
from pmo_agents.config import settings
from pmo_agents.connectors.slack_client import RealSlackClient


def test_the_real_client_reports_whether_the_slack_app_is_set_up(monkeypatch):
    monkeypatch.setattr(settings, "slack_client_id", None)
    monkeypatch.setattr(settings, "slack_client_secret", None)
    assert RealSlackClient().configured is False
    monkeypatch.setattr(settings, "slack_client_id", "id")
    monkeypatch.setattr(settings, "slack_client_secret", "secret")
    assert RealSlackClient().configured is True
