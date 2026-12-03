import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.registry import get_connector
from pmo_agents.connectors.slack_adapter import SlackCommsConnector


def test_get_connector_returns_a_slack_comms_connector():
    adapter = get_connector("slack_comms", {"channel_id": "C1"}, {"bot_token": "xoxb-fake"})
    assert isinstance(adapter, SlackCommsConnector)
    assert adapter.config == {"channel_id": "C1"}
    assert adapter.credentials == {"bot_token": "xoxb-fake"}


def test_get_connector_raises_for_unknown_connector_type():
    with pytest.raises(ConnectorError):
        get_connector("not_a_real_type", {}, {})
