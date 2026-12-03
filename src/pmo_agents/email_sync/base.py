"""The shared contract both Gmail and Microsoft/Outlook (Graph) implementations honor. One
Protocol for both providers, mirroring calendar_sync/base.py's exact shape -- their REST shapes
differ (Gmail needs a per-message follow-up call to read full content; Graph returns full message
data in one list call), but the contract pmo-agents actually needs from either is identical.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass
class EmailMessage:
    external_id: str
    subject: str
    sender: str | None
    body: str
    occurred_at: datetime
    source_url: str | None = None
    # Provider labels or classification on the message (Gmail labelIds; Outlook's "focused"/"other"),
    # matched against the connection's skip_labels.
    labels: tuple[str, ...] = ()
    # To and Cc addresses: who else took part, for deciding whether a project team member did
    # (leader_sharing).
    recipients: tuple[str, ...] = ()


@dataclass
class EmailBatch:
    messages: list[EmailMessage]
    # None completes the scan. Provider state is opaque and encrypted by the caller.
    checkpoint: dict | None = None
    # Provider cursor for the next scan, committed only with the final evidence batch.
    completed_state: dict | None = None


class EmailClient(Protocol):
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Required: connect routes read it before sending
        anyone to the provider, and a client without it would send them to the provider's "missing client_id" page."""
        ...

    def build_authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict: ...

    def refresh_access_token(self, refresh_token: str) -> dict: ...

    def fetch_account_email(self, access_token: str) -> str | None: ...

    def list_recent_messages(self, access_token: str, since: datetime | None) -> list[EmailMessage]: ...

    def send_message(self, access_token: str, to_address: str, subject: str, body: str) -> str | None:
        """Returns the provider's message id when available -- always present for Gmail, always
        None for Microsoft (its sendMail returns 202 with no body -- a real, stated vendor
        limitation, not a bug)."""
        ...
