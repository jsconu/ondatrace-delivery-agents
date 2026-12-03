"""Protocols and data shapes for the connector layer -- pure data plumbing, no DB, no LLM.

Two separate protocols, not one generic Connector with optional methods: this codebase consistently
narrows interfaces to exactly what a caller needs (Risk Agent's narrowed upsert_risk schema, Comms
Agent's per-run-built tool schema), and the PPM/comms split is structurally permanent -- PPM tools
never send, comms tools always both pull and send. A single interface would force every call site
into hasattr/None feature-detection to find out which half a given adapter implements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


@dataclass
class ExternalTask:
    external_id: str
    title: str
    owner: str | None
    status: str
    due_date: date | None = None
    planned_start_date: date | None = None
    # The tool's own grouping of `status`, already in Ondatrace's words (not_started / in_progress /
    # done), when the tool has one -- e.g. Jira's status category. Used when the connector has no
    # explicit mapping for `status`, so a custom status name still lands in the right bucket.
    status_category: str | None = None
    source_url: str | None = None
    owner_email: str | None = None


@dataclass
class ExternalComm:
    external_id: str
    author: str | None
    body: str
    occurred_at: datetime
    source_url: str | None = None
    # Provider revision, when available. Slack uses edited.ts (or the original message ts).
    source_revision: str | None = None
    # Other people on the message (an email's To and Cc), for leader_sharing's team-member check.
    participants: tuple[str, ...] = ()


@dataclass
class SignalBatch:
    messages: list[ExternalComm]
    # Provider progress is opaque to orchestration and encrypted at rest; None means complete.
    checkpoint: dict | None = None


@dataclass
class SendResult:
    external_message_id: str | None
    delivered_at: datetime
    raw: dict = field(default_factory=dict)


class PPMConnector(Protocol):
    def pull_tasks(self, since: datetime | None) -> list[ExternalTask]: ...


class CommsConnector(Protocol):
    def pull_comms(self, since: datetime | None) -> list[ExternalComm]: ...
    def send_message(self, channel: str, text: str) -> SendResult: ...
