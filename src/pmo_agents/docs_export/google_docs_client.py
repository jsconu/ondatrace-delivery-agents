"""The only module that talks to Google's own OAuth/Drive APIs. Mirrors calendar_sync/
google_client.py's exact Protocol-based seam.

Confirmed against Google's own OAuth 2.0 (developers.google.com/identity/protocols/oauth2/
web-server) and Drive API v3 upload docs (developers.google.com/drive/api/guides/manage-uploads)
directly (2026-09-08), not from memory -- re-verify if this stops working, since vendor APIs drift.

Reuses the IDENTICAL Google OAuth/token/userinfo endpoints calendar_sync/google_client.py and
email_sync/gmail_client.py already use (Google's OAuth is provider-account-level, not
API-specific) -- only the scope string differs. Deliberately uses a SEPARATE OAuth app
(google_docs_client_id/secret, not the calendar or Gmail ones) -- a real Google Cloud OAuth client
is scoped to the APIs/scopes it requests.

The real mechanism: Drive's own multipart upload auto-CONVERTS uploaded HTML into a native, fully
editable Google Doc when mimeType is set to application/vnd.google-apps.document -- no separate
Docs API batchUpdate insert-text calls needed. Least-privilege scope: drive.file (access only to
files this app itself created, confirmed as Google's own documented least-privileged choice, not
full Drive access).
"""

from __future__ import annotations

import json

import httpx

from pmo_agents.config import settings
from pmo_agents.docs_export.base import DocSection, ExportedDocument
from pmo_agents.docs_export.errors import DocsAuthError, DocumentNotFoundError

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"

_SCOPES = "https://www.googleapis.com/auth/drive.file email"


class GoogleDocsClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.google_docs_client_id and settings.google_docs_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.google_docs_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": _SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_docs_client_id,
                    "client_secret": settings.google_docs_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        response.raise_for_status()
        return response.json()

    def refresh_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "refresh_token": refresh_token,
                    "client_id": settings.google_docs_client_id,
                    "client_secret": settings.google_docs_client_secret,
                    "grant_type": "refresh_token",
                },
            )
        if response.status_code >= 400:
            raise DocsAuthError(f"Google token refresh failed: {response.text}")
        # Google's own refresh response typically omits refresh_token (the original stays valid) --
        # tools.py::get_valid_access_token keeps the existing one on file when this key is absent.
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_USERINFO_URL, headers=headers)
        response.raise_for_status()
        return response.json().get("email")

    def create_document(self, access_token: str, title: str, sections: list[DocSection]) -> ExportedDocument:
        html = _sections_to_html(title, sections)
        metadata = {"name": title, "mimeType": "application/vnd.google-apps.document"}
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"uploadType": "multipart", "fields": "id,webViewLink"}
        files = {
            "metadata": (None, json.dumps(metadata), "application/json; charset=UTF-8"),
            "media": (None, html, "text/html"),
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.post(_UPLOAD_URL, headers=headers, params=params, files=files)
        response.raise_for_status()
        data = response.json()
        return ExportedDocument(external_file_id=data["id"], external_url=data.get("webViewLink"))

    def update_document(
        self, access_token: str, external_file_id: str, title: str, sections: list[DocSection],
    ) -> ExportedDocument:
        html = _sections_to_html(title, sections)
        metadata = {"name": title}
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"uploadType": "multipart", "fields": "id,webViewLink"}
        files = {
            "metadata": (None, json.dumps(metadata), "application/json; charset=UTF-8"),
            "media": (None, html, "text/html"),
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.patch(f"{_UPLOAD_URL}/{external_file_id}", headers=headers, params=params, files=files)
        if response.status_code == 404:
            raise DocumentNotFoundError(external_file_id)
        response.raise_for_status()
        data = response.json()
        return ExportedDocument(external_file_id=data["id"], external_url=data.get("webViewLink"))


def _sections_to_html(title: str, sections: list[DocSection]) -> str:
    parts = [f"<h1>{_escape(title)}</h1>"]
    for section in sections:
        if section.heading:
            parts.append(f"<h2>{_escape(section.heading)}</h2>")
        for paragraph in section.paragraphs:
            parts.append(f"<p>{_escape(paragraph)}</p>")
        if section.bullets:
            items = "".join(f"<li>{_escape(b)}</li>" for b in section.bullets)
            parts.append(f"<ul>{items}</ul>")
    return "\n".join(parts)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
