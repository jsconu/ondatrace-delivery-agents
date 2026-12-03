import pytest

from pmo_agents.config import settings
from pmo_agents.connectors.errors import SlackApiError
from pmo_agents.connectors.slack_client import RealSlackClient, _check_ok


def test_check_ok_passes_through_a_successful_response():
    data = {"ok": True, "channels": []}
    assert _check_ok(data) is data


def test_check_ok_raises_slack_api_error_on_in_band_failure():
    with pytest.raises(SlackApiError) as exc_info:
        _check_ok({"ok": False, "error": "channel_not_found"})
    assert exc_info.value.slack_error_code == "channel_not_found"


def test_check_ok_defaults_to_unknown_error_when_error_key_missing():
    with pytest.raises(SlackApiError) as exc_info:
        _check_ok({"ok": False})
    assert exc_info.value.slack_error_code == "unknown_error"


def test_build_authorize_url_includes_client_id_scope_redirect_and_state(monkeypatch):
    monkeypatch.setattr(settings, "slack_client_id", "CLIENT123")
    url = RealSlackClient().build_authorize_url("statetoken", "https://example.test/oauth/slack/callback")
    assert url.startswith("https://slack.com/oauth/v2/authorize?")
    assert "client_id=CLIENT123" in url
    assert "state=statetoken" in url
    assert "chat%3Awrite" in url or "chat:write" in url
    assert "redirect_uri=https%3A%2F%2Fexample.test%2Foauth%2Fslack%2Fcallback" in url
