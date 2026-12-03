"""Pre-ingestion contract for *host-supplied* evidence (Claude/ChatGPT).

No database writes or connector access live here. Do not expose as an MCP tool until
the caller's grant, project membership, consent, retention and visibility have been
checked on the server. Existing add_signal is org-visible and MUST NOT be used as
a shortcut for transferring private host connector results.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

_HOSTS = frozenset({"claude", "chatgpt"})
_PROVIDERS = frozenset({"slack", "jira", "google", "microsoft", "teams", "other"})
# What a person's Claude may call the tool (any name up to 30 characters). Known products map onto the stored
# group; any other name is stored as "other" with the name kept at the front of the note, so no migration is needed.
_PROVIDER_ALIASES = {
    "gmail": "google", "google_drive": "google", "drive": "google", "google_docs": "google", "docs": "google",
    "google_calendar": "google", "gcal": "google", "outlook": "microsoft", "onedrive": "microsoft",
    "sharepoint": "microsoft", "microsoft_teams": "teams", "office365": "microsoft", "m365": "microsoft",
}
_RESERVED = frozenset({
    "verified", "verification_status", "audience", "shared", "is_public",
    "owner_user_id", "viewer_user_id", "org_id", "organization_id", "permissions",
    "can_read", "can_write", "source_healthy", "coverage_complete", "source_token",
    "access_token", "refresh_token",
})
_MAX_TEXT = 3000
_MAX_REF = 500


class HostEvidenceError(ValueError):
    """Untrusted host evidence cannot be accepted for staging."""


def _text(value: object, name: str, limit: int, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise HostEvidenceError(f"{name} must be text")
    value = value.strip()
    if required and not value:
        raise HostEvidenceError(f"{name} is required")
    if len(value) > limit:
        raise HostEvidenceError(f"{name} is too long")
    return value or None


def _source_time(raw: object) -> str | None:
    if raw is None:
        return None
    value = _text(raw, "occurred_at", 64, required=True)
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HostEvidenceError("occurred_at must be an ISO-8601 timestamp") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise HostEvidenceError("occurred_at must include a timezone")
    return dt.astimezone(timezone.utc).isoformat()


def stage_host_evidence(
    payload: dict,
    *,
    authenticated_user_id: str,
    authenticated_org_id: str,
    authorized_project_ids: set[str],
    received_at: datetime | None = None,
) -> dict:
    """Build a private, explicitly unverified staging envelope, **not** a saved signal.

    The caller MUST obtain authenticated ids and authorized project ids from server
    permission checks, not from host payload fields. No content is persisted here.
    """
    if not isinstance(payload, dict):
        raise HostEvidenceError("evidence must be an object")
    forbidden = set(payload).intersection(_RESERVED)
    if forbidden:
        raise HostEvidenceError("host evidence cannot assert permissions or verification")
    try:
        user_id = str(UUID(authenticated_user_id))
        org_id = str(UUID(authenticated_org_id))
        project_id = str(UUID(str(payload.get("project_id", ""))))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HostEvidenceError("valid authenticated ids and project_id are required") from exc
    if project_id not in authorized_project_ids:
        raise HostEvidenceError("project is not available to this member")
    host = _text(payload.get("host"), "host", 20, required=True)
    provider = _text(payload.get("provider"), "provider", 30, required=True)
    if host not in _HOSTS or not provider:
        raise HostEvidenceError("host must be claude or chatgpt, and provider must name the tool the note came from")
    named = ""
    key = re.sub(r"[^a-z0-9]+", "_", provider.lower()).strip("_")
    if key in _PROVIDERS:
        provider = key
    elif key in _PROVIDER_ALIASES:
        provider = _PROVIDER_ALIASES[key]
    else:
        named, provider = provider, "other"
    observation = _text(payload.get("observation"), "observation", _MAX_TEXT, required=True)
    if named:
        observation = _text(f"({named}) {observation}"[:_MAX_TEXT], "observation", _MAX_TEXT, required=True)
    source_id = _text(payload.get("source_id"), "source_id", _MAX_REF)
    source_url = _text(payload.get("source_url"), "source_url", _MAX_REF)
    if source_url:
        try:
            parsed = urlsplit(source_url)
            hostname = parsed.hostname
            parsed.port  # validate malformed ports without requiring one
        except ValueError as exc:
            raise HostEvidenceError("source_url must be a valid HTTPS link") from exc
        if (parsed.scheme != "https" or not hostname or parsed.username is not None
                or parsed.password is not None or any(ord(c) < 32 or ord(c) == 127 for c in source_url)):
            raise HostEvidenceError("source_url must be an HTTPS link without credentials")
        # Links can contain short-lived provider tokens. Never persist those as
        # source references. Safe Jira issue keys and Slack message IDs remain valid.
        secret_keys = {
            "token", "access_token", "refresh_token", "id_token",
            "api_key", "apikey", "key", "client_secret", "secret", "credential", "password",
            "authorization", "auth", "code", "session", "session_key",
            "signature", "sig", "x_amz_signature", "x_amz_credential",
            "x_goog_signature", "x_goog_credential",
        }
        def credential_key(key: str) -> bool:
            normalized = re.sub(r"[-.]", "_", key.strip().lower())
            return (normalized in secret_keys or normalized.endswith(("_token", "_secret", "_signature"))
                    or normalized.startswith(("token_", "secret_", "signature_")))
        if (any(credential_key(key) for key, _ in parse_qsl(parsed.query, keep_blank_values=True))
                or any(credential_key(key) for key, _ in parse_qsl(parsed.fragment, keep_blank_values=True))):
            raise HostEvidenceError("source_url may not contain authentication or signed-link parameters")
    occurred = _source_time(payload.get("occurred_at"))
    now = received_at or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise HostEvidenceError("received_at must include a timezone")
    return {
        "origin": "host_supplied",
        "verification_status": "unverified_by_ondatrace",
        "audience": "submitter_only",
        "user_id": user_id,
        "org_id": org_id,
        "project_id": project_id,
        "host": host,
        "provider": provider,
        "observation": observation,
        "source_id": source_id,
        "source_url": source_url,
        "occurred_at": occurred,
        "received_at": now.astimezone(timezone.utc).isoformat(),
        "coverage_complete": False,
    }
