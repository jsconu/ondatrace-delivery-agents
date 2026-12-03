"""DB reads/writes for the connector layer. Own _jsonb/_json_default copy per this codebase's
per-module convention (this exact date/UUID serialization bug has hit multiple times already, so
it's defensively copied into every new tools.py from day one rather than shared).
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

from pmo_agents.connectors.base import ExternalComm, ExternalTask
from pmo_agents.connectors.errors import (
    ConnectorCategoryMismatchError,
    ConnectorDisabledError,
    ConnectorNotFoundError,
)
from pmo_agents.encryption import decrypt_credentials_dict, encrypt_credentials_dict
from pmo_agents.schedule.plan_home import adopt_task, claim_ondatrace_task
from pmo_agents.schedule.sources import record_task_source, source_name
from pmo_agents.schedule.source_refresh import lock_source_refresh, retain_approved_fields
from pmo_agents.signal_quality import default_source_reliability
from pmo_agents.provenance import source_url


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def create_org_connector(
    conn, org_id: str, project_id: str | None, connector_type: str, category: str,
    config: dict | None = None, credentials: dict | None = None, enabled: bool = True,
    display_name: str | None = None,
) -> str:
    from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
    if connector_type in PERSONAL_SIGNAL_TYPES:
        import uuid
        owner = str(uuid.UUID(str((config or {}).get('owner_user_id'))))
        if category != 'signal' or project_id is not None:
            raise ValueError('Native evidence connectors are read-only signals')
        if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s', (org_id, owner)).fetchone():
            raise ValueError('The connecting member must belong to this organization')
    row = conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category, display_name, "
        "config, credentials, enabled) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (org_id, project_id, connector_type, category, display_name,
         _jsonb(config or {}), _jsonb(encrypt_credentials_dict(credentials or {})), enabled),
    ).fetchone()
    return str(row["id"])


def fetch_connector_row(conn, org_id: str, org_connector_id: str) -> dict | None:
    """Unlike fetch_enabled_connector, no enabled/category fail-closed gate -- deliberately, since
    this is used mid-setup (e.g. Slack's choose-channel step, Phase 50) on a connector that isn't
    enabled yet. Ownership (org_id match) is still checked."""
    row = conn.execute(
        "SELECT * FROM org_connectors WHERE id = %s AND org_id = %s", (org_connector_id, org_id),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["credentials"] = decrypt_credentials_dict(result["credentials"])
    return result


def set_connector_config_and_enable(conn, org_connector_id: str, config: dict) -> None:
    """Finishes a connector's setup (Phase 50's Slack choose-channel step): writes the real config
    (e.g. the chosen channel) and flips enabled=True in one step -- a connector created mid-OAuth
    with enabled=False can't be synced/sent through until this runs, via the existing
    ConnectorDisabledError fail-closed gate already built in Phase 8."""
    conn.execute(
        "UPDATE org_connectors SET config = %s, enabled = true WHERE id = %s",
        (_jsonb(config), org_connector_id),
    )


def delete_org_connector(conn, org_id: str, project_id: str, org_connector_id: str) -> bool:
    """Hard delete, matching delete_session's own hard-revoke precedent. Safe per migration 005's
    FK design -- comms_deliveries.org_connector_id is ON DELETE SET NULL, and synced
    tasks/comms_log.external_source are plain text, not FKs, so historical synced data is
    untouched by a disconnect. Returns False if no matching row existed (wrong org/project/id)."""
    result = conn.execute(
        "DELETE FROM org_connectors WHERE id = %s AND org_id = %s AND project_id = %s",
        (org_connector_id, org_id, project_id),
    )
    return result.rowcount > 0


def delete_org_level_connector(conn, org_id: str, org_connector_id: str) -> bool:
    """Sibling of delete_org_connector for a category='signal' (project_id IS NULL) row -- SQL's
    NULL = NULL is UNKNOWN, not TRUE, so the existing function's `project_id = %s` clause can never
    match one. Returns False if no matching org-level row existed."""
    result = conn.execute(
        "DELETE FROM org_connectors WHERE id = %s AND org_id = %s AND project_id IS NULL",
        (org_connector_id, org_id),
    )
    return result.rowcount > 0


def insert_inbox_message_from_external(
    conn, org_id: str, org_connector_id: str, connector_type: str, external_comm: ExternalComm,
    owner_user_id: str | None = None, readers: set[str] | None = None,
) -> str | None:
    """Idempotent by (org_id, external_source, external_id), mirroring upsert_comm_from_external's
    exact DO-NOTHING-on-duplicate shape but targeting inbox_messages (org-level) instead of
    comms_log (project-level) -- the write path for a signal connector's pulled messages.

    owner_user_id marks the message personal to that user (their connected email or calendar):
    only they may read it (source_access.py). Leave it None for org-wide connectors.

    readers restricts the message to those members (a private Slack channel's members,
    connectors/slack_private.py); an empty set means no one."""
    if connector_type == 'slack_signal':
        from pmo_agents.connectors.slack_lifecycle import allow_import
        if not allow_import(conn, org_id, org_connector_id, external_comm):
            return None
    row = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, occurred_at, external_id, external_source, "
        "source_reliability, is_personal, owner_user_id, source_url, participants, access_mode) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (org_id, external_source, external_id) WHERE external_id IS NOT NULL "
        "DO NOTHING RETURNING id",
        (
            org_id, connector_type, external_comm.author, external_comm.body,
            external_comm.occurred_at, external_comm.external_id, org_connector_id,
            default_source_reliability(connector_type), owner_user_id is not None, owner_user_id, source_url(external_comm.source_url),
            [str(p) for p in getattr(external_comm, "participants", ()) or ()][:100],
            "org" if readers is None else "restricted",
        ),
    ).fetchone()
    if row is not None and readers:
        conn.execute(
            "INSERT INTO source_access_grants (org_id, message_id, user_id) "
            "SELECT %s, %s, uid::uuid FROM unnest(%s::text[]) AS uid ON CONFLICT DO NOTHING",
            (org_id, row["id"], sorted(readers)),
        )
    if row is None and source_url(external_comm.source_url):
        # Enrich a duplicate's missing link without mutating evidence, ownership or sync counts.
        conn.execute('UPDATE inbox_messages SET source_url = %s WHERE org_id = %s AND external_source = %s '
                     'AND external_id = %s AND source_url IS NULL AND owner_user_id IS NOT DISTINCT FROM %s::uuid',
                     (source_url(external_comm.source_url), org_id, org_connector_id, external_comm.external_id, owner_user_id))
    return str(row["id"]) if row is not None else None


def _decrypt_row_credentials(rows: list[dict]) -> list[dict]:
    """Templates read non-secret informational fields straight off a listed connector's
    credentials dict (e.g. today.html's c.credentials.team_name) -- decrypt every row a list
    function returns, not just the single-row fetches."""
    for row in rows:
        row["credentials"] = decrypt_credentials_dict(row["credentials"])
    return rows


def list_connectors_for_project(conn, org_id: str, project_id: str) -> list[dict]:
    """Project-filtered, unlike list_org_connectors below (which is org-wide, for the send-draft
    picker). Powers the new per-project Connectors page (Phase 50)."""
    rows = conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND project_id = %s ORDER BY display_name, id",
        (org_id, project_id),
    ).fetchall()
    return _decrypt_row_credentials([dict(r) for r in rows])


def latest_sync_runs(conn, connector_ids: list[str]) -> dict[str, dict]:
    """Each connector's most recent background sync (job_runs, scheduled or event-triggered), keyed
    by connector id, so the Connectors page can say when it last synced and whether it worked."""
    if not connector_ids:
        return {}
    rows = conn.execute(
        "SELECT DISTINCT ON (scope_key) scope_key, status, finished_at, error FROM job_runs "
        "WHERE job_name IN ('connector_sync', 'connector_sync_triggered') AND scope_key = ANY(%s) "
        "ORDER BY scope_key, started_at DESC",
        ([str(c) for c in connector_ids],),
    ).fetchall()
    return {r["scope_key"]: dict(r) for r in rows}


def fetch_enabled_connector(conn, org_id: str, org_connector_id: str, expected_category: str) -> dict:
    """Fail-closed, mirroring entitlements.check_entitlement's shape: missing row, disabled, and
    wrong category each raise a distinct error rather than silently proceeding."""
    row = conn.execute(
        "SELECT * FROM org_connectors WHERE id = %s AND org_id = %s", (org_connector_id, org_id),
    ).fetchone()
    if row is None:
        raise ConnectorNotFoundError(org_connector_id)
    if not row["enabled"]:
        raise ConnectorDisabledError(org_connector_id)
    if row["category"] != expected_category:
        raise ConnectorCategoryMismatchError(org_connector_id, expected_category, row["category"])
    result = dict(row)
    result["credentials"] = decrypt_credentials_dict(result["credentials"])
    return result


def update_connector_credentials(conn, org_id: str, org_connector_id: str, credentials: dict) -> bool:
    """Replace one connector's encrypted credential envelope without changing its source identity."""
    result = conn.execute(
        "UPDATE org_connectors SET credentials = %s WHERE id = %s AND org_id = %s",
        (_jsonb(encrypt_credentials_dict(credentials)), org_connector_id, org_id),
    )
    return result.rowcount > 0


def update_last_synced_at(conn, org_connector_id: str) -> None:
    conn.execute("UPDATE org_connectors SET last_synced_at = now() WHERE id = %s", (org_connector_id,))


def log_unmapped_statuses(conn, org_id: str, org_connector_id: str, statuses: list[str]) -> None:
    if not statuses:
        return
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
        "VALUES (%s, 'connector_unmapped_status', %s)",
        (org_id, _jsonb({"org_connector_id": org_connector_id, "unmapped_statuses": sorted(set(statuses))})),
    )


def mark_tasks_missing_from_source(conn, project_id: str, org_connector_id: str, present_ids: list[str]) -> int:
    """After a complete snapshot from this connector: label tasks it no longer includes (deleted or
    moved in the source) and clear the label on any that came back. Returns how many tasks are now
    missing. An empty snapshot marks nothing, since a source that suddenly returns nothing at all is
    more likely a lost permission than a deleted project."""
    if present_ids:
        conn.execute(
            "UPDATE tasks SET missing_from_source_at = now() WHERE project_id = %s AND external_source = %s "
            "AND external_id IS NOT NULL AND external_id <> ALL(%s) AND missing_from_source_at IS NULL",
            (project_id, org_connector_id, present_ids),
        )
    conn.execute(
        "UPDATE tasks SET missing_from_source_at = NULL WHERE project_id = %s AND external_source = %s "
        "AND external_id = ANY(%s) AND missing_from_source_at IS NOT NULL",
        (project_id, org_connector_id, present_ids),
    )
    return conn.execute(
        "SELECT count(*) AS n FROM tasks WHERE project_id = %s AND external_source = %s "
        "AND missing_from_source_at IS NOT NULL",
        (project_id, org_connector_id),
    ).fetchone()["n"]


def upsert_task_from_external(
    conn, project_id: str, org_connector_id: str, external_task: ExternalTask, mapped_status: str,
) -> tuple[str, bool]:
    """Idempotent by (project_id, external_source, external_id). Source fields refresh except
    those established by an active approved task decision. Supplied values remain observations
    even when a canonical field is retained. Returns (task_id, was_created).

    A task new to Ondatrace that matches a line someone added here by hand (plan_home.py) merges into
    that line rather than showing twice."""
    org_id = lock_source_refresh(conn, project_id)
    claimed = claim_pending_for_external(conn, project_id, org_connector_id, external_task, mapped_status)
    if claimed:
        return claimed, False
    values = dict(title=external_task.title, owner=external_task.owner, status=mapped_status,
                  due_date=external_task.due_date, planned_start_date=external_task.planned_start_date)
    existing = conn.execute(
        'SELECT * FROM tasks WHERE project_id = %s AND external_source = %s AND external_id = %s FOR UPDATE',
        (project_id, org_connector_id, external_task.external_id),
    ).fetchone()
    if existing:
        values = retain_approved_fields(conn, org_id, project_id, existing, values)
    row = conn.execute(
        "INSERT INTO tasks (project_id, external_id, external_source, title, owner, status, "
        "due_date, planned_start_date) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (project_id, external_source, external_id) WHERE external_id IS NOT NULL "
        "DO UPDATE SET title = EXCLUDED.title, owner = EXCLUDED.owner, status = EXCLUDED.status, "
        "due_date = EXCLUDED.due_date, planned_start_date = EXCLUDED.planned_start_date "
        "RETURNING id, (xmax = 0) AS was_created",
        (
            project_id, external_task.external_id, org_connector_id, values['title'],
            values['owner'], values['status'], values['due_date'], values['planned_start_date'],
        ),
    ).fetchone()
    task_id = str(row["id"])
    # A file import passes the literal "csv_import" here and records its own, more specific source.
    if org_connector_id != "csv_import":
        connector = conn.execute(
            "SELECT connector_type FROM org_connectors WHERE id::text = %s", (org_connector_id,),
        ).fetchone()
        record_task_source(
            conn, task_id, connector["connector_type"] if connector else "connector", external_task.external_id,
            external_source=org_connector_id, external_id=external_task.external_id,
            fields=["title", "owner", "status", "due_date", "planned_start_date"],
            url=source_url(external_task.source_url),
            observed_values={"title": external_task.title, "owner": external_task.owner, "status": mapped_status,
                             **({"owner_email": external_task.owner_email} if connector and connector["connector_type"] == "jira_cloud_ppm" else {}),
                             "due_date": external_task.due_date, "planned_start_date": external_task.planned_start_date},
        )
    return task_id, bool(row["was_created"])


def claim_pending_for_external(
    conn, project_id: str, org_connector_id: str, external_task: ExternalTask, mapped_status: str | None,
) -> str | None:
    """Adopt a line added in Ondatrace by hand: give it the tool's identity and fields, and clear its
    "only in Ondatrace" flags. None when there's nothing to adopt."""
    lock_source_refresh(conn, project_id)
    if external_task.external_id:
        existing = conn.execute(
            "SELECT 1 FROM tasks WHERE project_id = %s AND external_source = %s AND external_id = %s",
            (project_id, org_connector_id, external_task.external_id),
        ).fetchone()
        if existing:
            return None
    task_id = claim_ondatrace_task(conn, project_id, external_task.title)
    if task_id is None:
        return None
    connector = None
    if org_connector_id != "csv_import":
        connector = conn.execute(
            "SELECT connector_type, display_name FROM org_connectors WHERE id::text = %s", (org_connector_id,),
        ).fetchone()
    tool_name = (connector["display_name"] or source_name(connector["connector_type"])) if connector else "the plan file"
    adopt_task(
        conn, task_id, tool_name, external_source=org_connector_id, external_id=external_task.external_id or None,
        values={
            "title": external_task.title, "owner": external_task.owner, "status": mapped_status,
            "due_date": external_task.due_date, "planned_start_date": external_task.planned_start_date,
        },
    )
    if org_connector_id != "csv_import":
        record_task_source(
            conn, task_id, connector["connector_type"] if connector else "connector", external_task.external_id,
            external_source=org_connector_id, external_id=external_task.external_id,
            fields=["title", "owner", "status", "due_date", "planned_start_date"],
            url=source_url(external_task.source_url),
            observed_values={"title": external_task.title, "owner": external_task.owner, "status": mapped_status,
                             **({"owner_email": external_task.owner_email} if connector and connector["connector_type"] == "jira_cloud_ppm" else {}),
                             "due_date": external_task.due_date, "planned_start_date": external_task.planned_start_date},
        )
    return task_id


def upsert_comm_from_external(
    conn, project_id: str, org_connector_id: str, connector_type: str, external_comm: ExternalComm,
) -> str | None:
    """Idempotent by (project_id, external_source, external_id) -- DO NOTHING on a duplicate,
    matching comms_log's pure append-only nature everywhere else in this codebase. Returns None
    when the row was a duplicate-skip (RETURNING yields nothing)."""
    if connector_type == 'slack_comms':
        from pmo_agents.connectors.slack_lifecycle import allow_import
        org = conn.execute('SELECT org_id FROM projects WHERE id = %s', (project_id,)).fetchone()
        if org is None or not allow_import(conn, str(org['org_id']), org_connector_id, external_comm):
            return None
    row = conn.execute(
        "INSERT INTO comms_log (project_id, source, author, body, external_id, external_source, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (project_id, external_source, external_id) WHERE external_id IS NOT NULL "
        "DO NOTHING RETURNING id",
        (
            project_id, connector_type, external_comm.author, external_comm.body,
            external_comm.external_id, org_connector_id, external_comm.occurred_at,
        ),
    ).fetchone()
    return str(row["id"]) if row is not None else None


def fetch_draft_for_send(conn, draft_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    return dict(row) if row else None


def fetch_draft_org_id(conn, draft_id: str) -> str | None:
    """comms_drafts.org_id is nullable (a project-scoped draft carries org_id only via its
    project) -- coalesce against the linked project's own org_id."""
    row = conn.execute(
        "SELECT COALESCE(cd.org_id, p.org_id) AS org_id FROM comms_drafts cd "
        "LEFT JOIN projects p ON p.id = cd.project_id WHERE cd.id = %s",
        (draft_id,),
    ).fetchone()
    return str(row["org_id"]) if row and row["org_id"] else None


def mark_draft_approved(conn, org_id: str, draft_id: str, approved_by: str | None = None) -> dict:
    """The interim manual approval step -- no approval UI exists yet. Idempotent: calling this
    again on an already-approved draft is a no-op, not an error. Raises if the draft was already
    rejected -- a rejected draft is a dead end in v1 (no un-reject), mirroring reject_draft's own
    symmetric guard against rejecting an already-approved draft."""
    actual_org_id = fetch_draft_org_id(conn, draft_id)
    if actual_org_id is None:
        raise ValueError(f"no comms_drafts row found with id {draft_id!r}")
    if actual_org_id != str(org_id):
        raise ValueError(f"draft {draft_id!r} does not belong to org {org_id!r}")

    row = conn.execute(
        "SELECT approval_status FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    if row["approval_status"] == "rejected":
        raise ValueError(f"draft {draft_id!r} is already rejected, cannot approve")
    if row["approval_status"] == "approved":
        return {"approved": True, "already_approved": True}

    conn.execute(
        "UPDATE comms_drafts SET approval_status = 'approved', approved_by = %s WHERE id = %s",
        (approved_by, draft_id),
    )
    return {"approved": True, "already_approved": False}


def reject_draft(conn, org_id: str, draft_id: str, reason: str | None = None) -> dict:
    """Mirrors mark_draft_approved's shape: org-ownership validation, idempotent no-op if already
    rejected. Raises if already approved -- an approved-then-sent draft must never be quietly
    flipped to rejected underneath a delivery record."""
    actual_org_id = fetch_draft_org_id(conn, draft_id)
    if actual_org_id is None:
        raise ValueError(f"no comms_drafts row found with id {draft_id!r}")
    if actual_org_id != str(org_id):
        raise ValueError(f"draft {draft_id!r} does not belong to org {org_id!r}")

    row = conn.execute(
        "SELECT approval_status FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    if row["approval_status"] == "rejected":
        return {"rejected": True, "already_rejected": True}
    if row["approval_status"] == "approved":
        raise ValueError(f"draft {draft_id!r} is already approved, cannot reject")

    conn.execute(
        "UPDATE comms_drafts SET approval_status = 'rejected', rejected_reason = %s WHERE id = %s",
        (reason, draft_id),
    )
    return {"rejected": True, "already_rejected": False}


def list_org_connectors(conn, org_id: str, category: str | None = None) -> list[dict]:
    """Org-wide, not project-filtered -- the send-draft picker calls this with category="comms".
    Consistent with the connector layer's own decision NOT to enforce project-matching between a
    draft and the connector used to deliver it (a connector's project_id scopes inbound sync only)."""
    if category is None:
        rows = conn.execute(
            "SELECT * FROM org_connectors WHERE org_id = %s ORDER BY display_name, id", (org_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM org_connectors WHERE org_id = %s AND category = %s ORDER BY display_name, id",
            (org_id, category),
        ).fetchall()
    return _decrypt_row_credentials([dict(r) for r in rows])


def list_deliveries_for_draft(conn, draft_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM comms_deliveries WHERE draft_id = %s ORDER BY sent_at DESC", (draft_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def insert_delivery_record(
    conn, draft_id: str, org_connector_id: str | None, connector_type: str, channel: str | None,
    delivery_status: str, external_message_id: str | None = None, error_detail: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO comms_deliveries (draft_id, org_connector_id, connector_type, channel, "
        "delivery_status, external_message_id, error_detail) VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "RETURNING id",
        (draft_id, org_connector_id, connector_type, channel, delivery_status, external_message_id, error_detail),
    ).fetchone()
    return str(row["id"])


# --- Phase D: Slack event-triggered syncs -----------------------------------------------------

def mark_connector_sync_pending(conn, org_connector_id: str) -> None:
    """A source event or incomplete native scan needs another bounded sync. Idempotent: repeated
    requests before the worker catches up refresh requested_at, never pile up extra rows."""
    conn.execute(
        "INSERT INTO pending_connector_syncs (org_connector_id) VALUES (%s) "
        "ON CONFLICT (org_connector_id) DO UPDATE SET requested_at = now()",
        (org_connector_id,),
    )


def clear_connector_sync_pending(conn, org_connector_id: str) -> None:
    """Called after a completed sync. Never called on failure or an incomplete native batch -- the
    row survives so the connector is retried, the same "a failure just waits for the next due
    check" semantics every other job in this app already has."""
    conn.execute("DELETE FROM pending_connector_syncs WHERE org_connector_id = %s", (org_connector_id,))


def resolve_slack_connectors_for_event(conn, team_id: str, channel_id: str) -> list[dict]:
    """Every enabled Slack-backed connector (comms or signal) pointed at this team+channel --
    normally one, but returns every match rather than assuming uniqueness, since a real Slack
    workspace could in principle be connected from more than one local org.

    org_connectors.config (channel_id) is plain jsonb and filterable in SQL; .credentials
    (team_id) is encrypted at rest as one opaque blob (pmo_agents/encryption.py) and is NOT
    filterable in SQL -- team_id is checked in Python after decrypting each of the (normally very
    few) channel_id matches."""
    rows = conn.execute(
        "SELECT id, org_id, category, credentials FROM org_connectors WHERE enabled "
        "AND connector_type IN ('slack_comms', 'slack_signal') AND config->>'channel_id' = %s",
        (channel_id,),
    ).fetchall()
    matches = []
    for row in rows:
        credentials = decrypt_credentials_dict(row["credentials"])
        if credentials.get("team_id") == team_id:
            matches.append({"id": str(row["id"]), "org_id": str(row["org_id"]), "category": row["category"]})
    return matches
