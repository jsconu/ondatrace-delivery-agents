"""Maps a connector_type string to its adapter constructor. "fake_ppm"/"fake_comms" prove the
abstraction with no external process at all; "mcp_ppm"/"mcp_comms" (Phase 45) prove it again
against a real MCP server (any stdio server -- see connectors/demo_mcp_server.py for the bundled
reference target). A specific real vendor's own MCP server (once OAuth/remote-HTTP transport is
built) gets added here the same way: one connector_type at a time, once real credentials exist,
each implementing PPMConnector or CommsConnector unchanged.
"""

from __future__ import annotations

from typing import Callable

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.native_signals import (
    TeamsSignalConnector, SalesforceSignalConnector, SmartsheetSignalConnector,
)
from pmo_agents.connectors.fake_adapter import FakeCommsConnector, FakePPMConnector
from pmo_agents.connectors.jira_adapter import JiraCloudConnector
from pmo_agents.connectors.kantata import KantataSignalConnector
from pmo_agents.connectors.mcp_adapter import McpCommsConnector, McpPPMConnector
from pmo_agents.connectors.slack_adapter import SlackCommsConnector

CONNECTOR_FACTORIES: dict[str, Callable[[dict, dict], object]] = {
    "teams_signal": TeamsSignalConnector,
    "salesforce_signal": SalesforceSignalConnector,
    "smartsheet_signal": SmartsheetSignalConnector,
    "kantata_signal": KantataSignalConnector,
    "fake_ppm": FakePPMConnector,
    "fake_comms": FakeCommsConnector,
    "mcp_ppm": McpPPMConnector,
    "mcp_comms": McpCommsConnector,
    "slack_comms": SlackCommsConnector,
    "slack_signal": SlackCommsConnector,  # same adapter class -- only pull_comms is ever called
    "jira_cloud_ppm": JiraCloudConnector,
}


def get_connector(connector_type: str, config: dict, credentials: dict):
    factory = CONNECTOR_FACTORIES.get(connector_type)
    if factory is None:
        raise ConnectorError(f"unknown connector_type: {connector_type!r}")
    return factory(config, credentials)

