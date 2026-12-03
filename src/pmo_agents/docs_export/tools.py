"""Connection CRUD, token-refresh logic, and the export-in-place entry point. No HTTP calls of its
own -- those live in the client modules (google_docs_client.py/word_client.py); this module is
pure DB + orchestration logic, fully testable against FakeDocsClient. Mirrors calendar_sync/
tools.py's/email_sync/tools.py's exact shape throughout.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken

from pmo_agents.docs_export.base import DocSection, DocsClient
from pmo_agents.docs_export.errors import DocsAuthError, DocumentNotFoundError
from pmo_agents import personal_connections
from pmo_agents.encryption import decrypt_text

_EXPIRY_BUFFER = timedelta(seconds=60)


def _expires_at_from(token_data: dict) -> datetime | None:
    expires_in = token_data.get("expires_in")
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


def _decrypt_token(value: str | None) -> str | None:
    """Own copy per this codebase's per-module norm -- mirrors calendar_sync.tools's identical
    helper. Falls back to the raw value on InvalidToken (a legacy row stored before encryption
    existed), but a genuinely missing ENCRYPTION_KEY still raises loudly via decrypt_text itself."""
    if value is None:
        return None
    try:
        return decrypt_text(value)
    except InvalidToken:
        return value


def _decrypt_connection_row(row: dict) -> dict:
    row["access_token"] = _decrypt_token(row["access_token"])
    row["refresh_token"] = _decrypt_token(row["refresh_token"])
    return row


_STORE = personal_connections.Store("user_docs_connections", DocsAuthError)


def create_connection(conn, user_id: str, provider: str, token_data: dict, account_email: str | None) -> str:
    return personal_connections.save(conn, _STORE, user_id, provider, token_data, account_email)


def fetch_connections_for_user(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM user_docs_connections WHERE user_id = %s ORDER BY provider", (user_id,)
    ).fetchall()
    return [_decrypt_connection_row(dict(r)) for r in rows]


def fetch_connection(conn, user_id: str, connection_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM user_docs_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    ).fetchone()
    return _decrypt_connection_row(dict(row)) if row is not None else None


def delete_connection(conn, user_id: str, connection_id: str) -> bool:
    result = conn.execute(
        "DELETE FROM user_docs_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    )
    return result.rowcount > 0


def get_valid_access_token(conn, connection: dict, docs_client: DocsClient) -> str:
    return personal_connections.valid_access_token(conn, _STORE, connection, docs_client.refresh_access_token)


def _with_footer(sections: list[DocSection]) -> list[DocSection]:
    footer = DocSection(paragraphs=[f"Generated {datetime.now(timezone.utc).isoformat()} by pmo-agents."])
    return [*sections, footer]


def export_document(
    conn, user_id: str, connection_id: str, docs_client: DocsClient,
    source_type: str, source_id: str, title: str, sections: list[DocSection],
) -> dict:
    """Looks up an existing doc_exports row for (connection_id, source_type, source_id). None ->
    create_document + INSERT the tracking row. Exists -> update_document; on
    DocumentNotFoundError (the user deleted the doc externally), falls back to create_document and
    UPDATEs the tracking row's external_file_id/external_url in place -- byte-for-byte the same
    fallback shape calendar_sync.tools.push_project_milestones already established. Returns
    {"external_url": str | None, "created": bool}."""
    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        raise ValueError("no such docs connection for this user")

    access_token = get_valid_access_token(conn, connection, docs_client)
    full_sections = _with_footer(sections)

    existing = conn.execute(
        "SELECT id, external_file_id FROM doc_exports "
        "WHERE user_docs_connection_id = %s AND source_type = %s AND source_id = %s",
        (connection_id, source_type, source_id),
    ).fetchone()

    if existing is None:
        result = docs_client.create_document(access_token, title, full_sections)
        conn.execute(
            "INSERT INTO doc_exports (user_docs_connection_id, source_type, source_id, external_file_id, external_url) "
            "VALUES (%s, %s, %s, %s, %s)",
            (connection_id, source_type, source_id, result.external_file_id, result.external_url),
        )
        return {"external_url": result.external_url, "created": True}

    try:
        result = docs_client.update_document(access_token, existing["external_file_id"], title, full_sections)
        conn.execute(
            "UPDATE doc_exports SET external_url = %s, exported_at = now() WHERE id = %s",
            (result.external_url, existing["id"]),
        )
        return {"external_url": result.external_url, "created": False}
    except DocumentNotFoundError:
        result = docs_client.create_document(access_token, title, full_sections)
        conn.execute(
            "UPDATE doc_exports SET external_file_id = %s, external_url = %s, exported_at = now() WHERE id = %s",
            (result.external_file_id, result.external_url, existing["id"]),
        )
        return {"external_url": result.external_url, "created": True}
