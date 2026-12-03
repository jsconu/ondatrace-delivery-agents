"""Scriptable, in-memory reference adapters -- prove the PPMConnector/CommsConnector abstraction
end-to-end without needing real credentials for any external tool, directly analogous to
tests/fixtures/personas.py::FakeLLMClient proving the LLM tool-use loop without a real API call.

Lives in src/, not tests/fixtures/, since "fake_ppm"/"fake_comms" are the only connector_types this
pass actually ships -- reachable from the CLI/registry for a real end-to-end demo, not just test
scaffolding. Real per-tool adapters (jira.py, slack.py, ...) get added to registry.py later, one at
a time, against this same interface, once real credentials exist.
"""

from __future__ import annotations

from datetime import date, datetime

from pmo_agents.connectors.base import ExternalComm, ExternalTask, SendResult


def _as_date(value):
    # config is stored as jsonb on org_connectors -- a real date/datetime object seeded in-memory
    # (e.g. in an offline test) round-trips through JSON as an ISO string once read back from the
    # DB, so this must accept either shape rather than assuming the caller always hands back a
    # native object.
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _as_datetime(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def _as_task(d: dict) -> ExternalTask:
    return ExternalTask(
        external_id=d["external_id"],
        title=d["title"],
        owner=d.get("owner"),
        status=d["status"],
        due_date=_as_date(d.get("due_date")),
        planned_start_date=_as_date(d.get("planned_start_date")),
    )


def _as_comm(d: dict) -> ExternalComm:
    return ExternalComm(
        external_id=d["external_id"],
        author=d.get("author"),
        body=d["body"],
        occurred_at=_as_datetime(d["occurred_at"]),
    )


class FakePPMConnector:
    """config["scripted_tasks"]: list of dicts matching ExternalTask's fields -- the fixed dataset
    returned by pull_tasks, mirroring FakeLLMClient(scripted_results)'s pattern. `since` is honored
    if scripted tasks carry no timestamp of their own to filter by -- this fake ignores `since`
    entirely and always returns the full scripted set, since ordering/filtering behavior is a
    concern for a real adapter's own API semantics, not something worth faking here."""

    def __init__(self, config: dict, credentials: dict):
        self.config = config
        self.credentials = credentials

    def pull_tasks(self, since: datetime | None = None) -> list[ExternalTask]:
        return [_as_task(d) for d in self.config.get("scripted_tasks", [])]


class FakeCommsConnector:
    """config["scripted_comms"]: list of dicts matching ExternalComm's fields, returned verbatim by
    pull_comms regardless of `since` (same reasoning as FakePPMConnector). send_message records
    every call into self.sent_messages for test assertions, mirroring
    FakeLLMClient.sent_messages_log, and returns a deterministic SendResult."""

    def __init__(self, config: dict, credentials: dict):
        self.config = config
        self.credentials = credentials
        self.sent_messages: list[dict] = []

    def pull_comms(self, since: datetime | None = None) -> list[ExternalComm]:
        return [_as_comm(d) for d in self.config.get("scripted_comms", [])]

    def send_message(self, channel: str, text: str) -> SendResult:
        self.sent_messages.append({"channel": channel, "text": text})
        return SendResult(
            external_message_id=f"fake-msg-{len(self.sent_messages)}",
            delivered_at=datetime.now(),
            raw={"channel": channel},
        )
