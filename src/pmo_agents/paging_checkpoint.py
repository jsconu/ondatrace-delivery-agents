"""Where an unfinished sync left off, stored between batches: email, connector signals, and meeting
transcripts (Teams, Zoom, Webex, Google Meet).

A checkpoint is sealed (encrypted, pmo_agents.encryption) and bound to a scope: the organization, the
connection, the person and the account identity it was made for. Reading it back under any other
scope fails, so one organization's paging state can never steer a read into another's, and a
reconnect as another account never resumes the old account's paging. The scan's start time is kept
in it, so a window is fixed when a scan starts, however many batches it takes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from pmo_agents.encryption import decrypt_text, encrypt_text

VERSION = 1


class CheckpointMismatch(ValueError):
    """The stored checkpoint wasn't made for this organization, connection, person and account."""


def scope(org_id, connection_id, user_id, account) -> list[str]:
    """`account`: the identity paging belongs to (an account email, compared case-insensitively, or an
    account generation id)."""
    return [str(org_id), str(connection_id), str(user_id), str(account or "").strip().casefold()]


def seal(scope: list[str], started_at: datetime, **fields) -> str:
    return encrypt_text(json.dumps({"version": VERSION, "scope": scope, "started_at": started_at.isoformat(), **fields}))


def read(stored: str | None, scope: list[str]) -> dict | None:
    """The checkpoint's fields (started_at as an aware datetime), or None when there's none. Raises
    CheckpointMismatch when it belongs to another scope or version."""
    if not stored:
        return None
    progress = json.loads(decrypt_text(stored))
    if progress.get("version") != VERSION or progress.get("scope") != scope:
        raise CheckpointMismatch("Sync progress does not belong to this connection and organization")
    if progress.get("started_at"):
        started = datetime.fromisoformat(progress["started_at"])
        progress["started_at"] = started if started.tzinfo else started.replace(tzinfo=timezone.utc)
    return progress
