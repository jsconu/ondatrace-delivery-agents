"""Content-free resource access/disclosure audit helpers.

This first tracer-bullet records only successful export actions. It intentionally does not accept
free-text metadata, source content, filenames, URLs, recipients, document bodies, or arbitrary
provider names.
"""
from __future__ import annotations

from uuid import UUID

_OBJECT_TYPES = {"project", "portfolio", "retrospective", "portfolio_review"}
_ACTIONS = {"export_pdf", "export_document"}
_DESTINATIONS = {"browser", "google", "microsoft"}


def record_export(
    conn,
    *,
    org_id: str,
    actor_user_id: str,
    object_type: str,
    object_id: str,
    action: str,
    destination: str,
) -> None:
    if object_type not in _OBJECT_TYPES:
        raise ValueError("invalid audit object type")
    if action not in _ACTIONS:
        raise ValueError("invalid audit action")
    if destination not in _DESTINATIONS:
        raise ValueError("invalid audit destination")
    org = str(UUID(str(org_id)))
    actor = str(UUID(str(actor_user_id)))
    obj = str(UUID(str(object_id)))
    conn.execute(
        """INSERT INTO resource_access_events
           (org_id,actor_user_id,object_type,object_id,action,destination)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (org, actor, object_type, obj, action, destination),
    )

