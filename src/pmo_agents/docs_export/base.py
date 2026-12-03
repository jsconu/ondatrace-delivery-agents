"""The shared contract both Google Docs and Microsoft Word implementations honor. One Protocol
for both providers -- their real rendering pipelines differ completely (Google's own HTML-to-Doc
conversion vs. a genuine .docx built server-side), but the contract pmo-agents actually needs from
either is identical: turn a provider-agnostic list of DocSection into a real, editable document,
and update that same document in place on a later call. Mirrors calendar_sync/base.py's and
email_sync/base.py's exact shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class DocSection:
    heading: str | None = None
    paragraphs: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)


@dataclass
class ExportedDocument:
    external_file_id: str
    external_url: str | None


class DocsClient(Protocol):
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Required: connect routes read it before sending
        anyone to the provider, and a client without it would send them to the provider's "missing client_id" page."""
        ...

    def build_authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict: ...

    def refresh_access_token(self, refresh_token: str) -> dict: ...

    def fetch_account_email(self, access_token: str) -> str | None: ...

    def create_document(self, access_token: str, title: str, sections: list[DocSection]) -> ExportedDocument: ...

    def update_document(
        self, access_token: str, external_file_id: str, title: str, sections: list[DocSection],
    ) -> ExportedDocument:
        """Raises DocumentNotFoundError if the file no longer exists on the provider side (e.g.
        the user deleted it externally) -- callers fall back to create_document, same fallback
        shape as calendar_sync's update_event -> CalendarEventNotFoundError."""
        ...
