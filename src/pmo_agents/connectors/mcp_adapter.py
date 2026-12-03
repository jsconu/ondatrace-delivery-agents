"""PPMConnector/CommsConnector implementations backed by a real MCP server (any stdio server, not
just this codebase's own demo one -- see demo_mcp_server.py for the reference target these are
proven against).

field_map lets a real server's differently-named JSON keys map onto ExternalTask/ExternalComm's
own field names -- mirrors status_mapping.py's own config-in-jsonb precedent, extended from status
vocabulary to field-name/tool-name mapping. An absent/empty field_map assumes the target tool's
JSON keys already match ExternalTask/ExternalComm's names verbatim (true for demo_mcp_server.py),
so pointing this adapter at the bundled demo server needs zero config beyond command/args.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from pmo_agents.connectors.base import ExternalComm, ExternalTask, SendResult
from pmo_agents.connectors.mcp_client import call_mcp_tool_sync


def _mapped(d: dict, field_map: dict, field: str):
    return d.get(field_map.get(field, field))


def _as_date(value):
    return date.fromisoformat(value) if value else None


def _as_datetime(value):
    return datetime.fromisoformat(value)


def map_task(raw: dict, field_map: dict) -> ExternalTask:
    return ExternalTask(
        external_id=_mapped(raw, field_map, "external_id"),
        source_url=_mapped(raw, field_map, "source_url"),
        title=_mapped(raw, field_map, "title"),
        owner=_mapped(raw, field_map, "owner"),
        status=_mapped(raw, field_map, "status"),
        due_date=_as_date(_mapped(raw, field_map, "due_date")),
        planned_start_date=_as_date(_mapped(raw, field_map, "planned_start_date")),
    )


def map_comm(raw: dict, field_map: dict) -> ExternalComm:
    return ExternalComm(
        external_id=_mapped(raw, field_map, "external_id"),
        source_url=_mapped(raw, field_map, "source_url"),
        author=_mapped(raw, field_map, "author"),
        body=_mapped(raw, field_map, "body"),
        occurred_at=_as_datetime(_mapped(raw, field_map, "occurred_at")),
    )


class McpPPMConnector:
    """config: {"command", "args", "env"?, "list_tasks_tool"? (default "list_tasks"), "field_map"?}."""

    def __init__(self, config: dict, credentials: dict):
        self.config = config
        self.credentials = credentials

    def pull_tasks(self, since: datetime | None = None) -> list[ExternalTask]:
        text = call_mcp_tool_sync(
            self.config["command"], self.config.get("args", []),
            self.config.get("list_tasks_tool", "list_tasks"),
            {"since": since.isoformat() if since else None},
            env=self.credentials.get("env"),
        )
        field_map = self.config.get("field_map", {})
        return [map_task(item, field_map) for item in json.loads(text)]


class McpCommsConnector:
    """config adds "list_comments_tool"? (default "list_comments"), "send_message_tool"? (default
    "send_message"), "send_message_args"? ({"channel_key", "text_key"}, default
    {"channel_key": "channel", "text_key": "text"}), "send_message_result_id_key"? (default
    "message_id")."""

    def __init__(self, config: dict, credentials: dict):
        self.config = config
        self.credentials = credentials

    def pull_comms(self, since: datetime | None = None) -> list[ExternalComm]:
        text = call_mcp_tool_sync(
            self.config["command"], self.config.get("args", []),
            self.config.get("list_comments_tool", "list_comments"),
            {"since": since.isoformat() if since else None},
            env=self.credentials.get("env"),
        )
        field_map = self.config.get("field_map", {})
        return [map_comm(item, field_map) for item in json.loads(text)]

    def send_message(self, channel: str, text: str) -> SendResult:
        args_map = self.config.get("send_message_args", {})
        channel_key = args_map.get("channel_key", "channel")
        text_key = args_map.get("text_key", "text")
        result_text = call_mcp_tool_sync(
            self.config["command"], self.config.get("args", []),
            self.config.get("send_message_tool", "send_message"),
            {channel_key: channel, text_key: text},
            env=self.credentials.get("env"),
        )
        raw = json.loads(result_text)
        id_key = self.config.get("send_message_result_id_key", "message_id")
        return SendResult(
            external_message_id=raw.get(id_key), delivered_at=datetime.now(), raw=raw,
        )

