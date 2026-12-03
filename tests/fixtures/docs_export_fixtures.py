"""FakeDocsClient -- mirrors tests/fixtures/calendar_fixtures.py::FakeCalendarClient's /
tests/fixtures/email_sync_fixtures.py::FakeEmailClient's role exactly: lets webapp/docs_export
tests exercise real OAuth-connect, create/update logic without ever calling the real Google/
Microsoft API. One fake class serves BOTH providers (identical Protocol)."""

from __future__ import annotations

from pmo_agents.docs_export.base import DocSection, ExportedDocument
from pmo_agents.docs_export.errors import DocsAuthError, DocumentNotFoundError


class FakeDocsClient:
    configured = True

    def __init__(self, should_fail_refresh: bool = False, should_fail_update: bool = False):
        self.should_fail_refresh = should_fail_refresh
        self.should_fail_update = should_fail_update
        self.created_documents: list[dict] = []
        self.updated_documents: list[dict] = []
        self.built_authorize_urls: list[tuple[str, str]] = []
        self.exchanged_codes: list[tuple[str, str]] = []
        self.refresh_calls: list[str] = []
        self._next_id = 0

    def _new_file_id(self) -> str:
        self._next_id += 1
        return f"file_{self._next_id}"

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        self.built_authorize_urls.append((state, redirect_uri))
        return f"https://docs.example/oauth/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        self.exchanged_codes.append((code, redirect_uri))
        return {"access_token": "fake-access-token", "refresh_token": "fake-refresh-token", "expires_in": 3600}

    def refresh_access_token(self, refresh_token: str) -> dict:
        self.refresh_calls.append(refresh_token)
        if self.should_fail_refresh:
            raise DocsAuthError("simulated refresh failure -- reconnect required")
        return {"access_token": "fake-refreshed-token", "expires_in": 3600}

    def fetch_account_email(self, access_token: str) -> str | None:
        return "fake-user@example.com"

    def create_document(self, access_token: str, title: str, sections: list[DocSection]) -> ExportedDocument:
        file_id = self._new_file_id()
        self.created_documents.append({"id": file_id, "title": title, "sections": sections})
        return ExportedDocument(external_file_id=file_id, external_url=f"https://docs.example/doc/{file_id}")

    def update_document(
        self, access_token: str, external_file_id: str, title: str, sections: list[DocSection],
    ) -> ExportedDocument:
        if self.should_fail_update:
            raise DocumentNotFoundError(external_file_id)
        self.updated_documents.append({"id": external_file_id, "title": title, "sections": sections})
        return ExportedDocument(external_file_id=external_file_id, external_url=f"https://docs.example/doc/{external_file_id}")
