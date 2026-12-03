"""The only module that talks to Microsoft's own identity/Graph OneDrive APIs. Mirrors
calendar_sync/microsoft_client.py's exact Protocol-based seam.

Confirmed against Microsoft's own identity platform v2.0 auth code flow
(learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow) and Graph API v1.0 "Upload
small files" docs (learn.microsoft.com/graph/api/driveitem-put-content) directly (2026-09-08), not
from memory -- re-verify if this stops working, since vendor APIs drift.

A real, confirmed asymmetry from Google, not glossed over: Graph has no HTML-to-Word
auto-conversion equivalent to Drive's mimeType-conversion trick, so a genuine .docx is built
server-side via python-docx (pure Python, no system-library requirement -- the same bias that
chose xhtml2pdf over weasyprint in Phase 48) and uploaded as raw bytes.

Real, FLAGGED uncertainty (see the Phase 55 plan's own Context section): the fetched docs confirm
Files.ReadWrite as the least-privileged delegated scope for the plain per-item content PUT
endpoint used here; a narrower Files.ReadWrite.AppFolder scope (restricted to a per-app special
folder, /me/drive/special/approot) exists in Graph but wasn't confirmed against this exact
endpoint by the fetched page. This module is written against Files.ReadWrite.AppFolder +
special/approot first; if real testing shows it doesn't behave as expected, the fallback is
isolated to _SCOPES and _APPROOT_BASE_URL below -- swap to "Files.ReadWrite" and
"https://graph.microsoft.com/v1.0/me/drive/root", nothing else in this module changes.
"""

from __future__ import annotations

import re
from io import BytesIO

import httpx
from docx import Document

from pmo_agents.config import settings
from pmo_agents.docs_export.base import DocSection, ExportedDocument
from pmo_agents.docs_export.errors import DocsAuthError, DocumentNotFoundError

_TENANT = "common"
_AUTHORIZE_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/authorize"
_TOKEN_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
_ME_URL = "https://graph.microsoft.com/v1.0/me"
_APPROOT_BASE_URL = "https://graph.microsoft.com/v1.0/me/drive/special/approot"
_ITEMS_URL = "https://graph.microsoft.com/v1.0/me/drive/items"

_SCOPES = (
    "offline_access https://graph.microsoft.com/Files.ReadWrite.AppFolder "
    "https://graph.microsoft.com/User.Read"
)

_DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class WordDocsClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.microsoft_docs_client_id and settings.microsoft_docs_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.microsoft_docs_client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": _SCOPES,
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_docs_client_id,
                    "client_secret": settings.microsoft_docs_client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": _SCOPES,
                },
            )
        response.raise_for_status()
        return response.json()

    def refresh_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_docs_client_id,
                    "client_secret": settings.microsoft_docs_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": _SCOPES,
                },
            )
        if response.status_code >= 400:
            raise DocsAuthError(f"Microsoft token refresh failed: {response.text}")
        # Microsoft routinely returns a NEW refresh_token that must replace the old one --
        # tools.py::get_valid_access_token handles this explicitly, same as calendar_sync/email_sync.
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_ME_URL, headers=headers)
        response.raise_for_status()
        data = response.json()
        return data.get("mail") or data.get("userPrincipalName")

    def create_document(self, access_token: str, title: str, sections: list[DocSection]) -> ExportedDocument:
        docx_bytes = _sections_to_docx_bytes(title, sections)
        filename = _sanitize_filename(title)
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": _DOCX_CONTENT_TYPE}
        with httpx.Client(timeout=30.0) as client:
            response = client.put(f"{_APPROOT_BASE_URL}:/{filename}.docx:/content", headers=headers, content=docx_bytes)
        response.raise_for_status()
        item = response.json()
        return ExportedDocument(external_file_id=item["id"], external_url=item.get("webUrl"))

    def update_document(
        self, access_token: str, external_file_id: str, title: str, sections: list[DocSection],
    ) -> ExportedDocument:
        docx_bytes = _sections_to_docx_bytes(title, sections)
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": _DOCX_CONTENT_TYPE}
        with httpx.Client(timeout=30.0) as client:
            response = client.put(f"{_ITEMS_URL}/{external_file_id}/content", headers=headers, content=docx_bytes)
        if response.status_code == 404:
            raise DocumentNotFoundError(external_file_id)
        response.raise_for_status()
        item = response.json()
        return ExportedDocument(external_file_id=item["id"], external_url=item.get("webUrl"))


def _sections_to_docx_bytes(title: str, sections: list[DocSection]) -> bytes:
    doc = Document()
    doc.add_heading(title, level=1)
    for section in sections:
        if section.heading:
            doc.add_heading(section.heading, level=2)
        for paragraph in section.paragraphs:
            doc.add_paragraph(paragraph)
        for bullet in section.bullets:
            doc.add_paragraph(bullet, style="List Bullet")
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _sanitize_filename(title: str) -> str:
    # OneDrive path segments can't contain \ / : * ? " < > | -- replace with a dash, and keep this
    # short enough to stay a sane, real filename regardless of how long a report title gets.
    safe = re.sub(r'[\\/:*?"<>|]', "-", title).strip()
    return (safe or "pmo-agents export")[:100]
