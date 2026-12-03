"""DB-writing layer for Project Import. Staging/lineage reads+writes plus the two per-row upsert
paths -- deliberately separate write paths per origin into the same tables (backlog_items/tasks),
mirroring this codebase's existing norm (schedule.tools.create_task vs.
connectors.tools.upsert_task_from_external, both writing `tasks`) rather than routing through
Backlog/BA's own LLM-tool-call code or a synthetic org_connectors row.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

from pmo_agents.connectors.base import ExternalTask
from pmo_agents.connectors.tools import claim_pending_for_external, upsert_task_from_external
from pmo_agents.schedule.sources import record_task_source
from pmo_agents.schedule.tools import create_milestone


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def stage_upload(
    conn, org_id: str, uploaded_by: str, target_project_id: str | None, mode: str,
    filename: str, headers: list[str], raw_rows: list[dict], detected_profile: str | None,
) -> str:
    row = conn.execute(
        "INSERT INTO project_import_uploads "
        "(org_id, uploaded_by, target_project_id, mode, filename, headers, raw_rows, detected_profile) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            org_id, uploaded_by, target_project_id, mode, filename,
            _jsonb(headers), _jsonb(raw_rows), detected_profile,
        ),
    ).fetchone()
    return str(row["id"])


def fetch_staged_upload(conn, org_id: str, upload_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM project_import_uploads WHERE id = %s AND org_id = %s", (upload_id, org_id)
    ).fetchone()
    return dict(row) if row else None


def delete_staged_upload(conn, upload_id: str) -> None:
    conn.execute("DELETE FROM project_import_uploads WHERE id = %s", (upload_id,))


def fetch_import_lineage_projects(conn, org_id: str) -> list[dict]:
    """The refresh picker's ONLY source; never a query against all projects -- an Intake-built
    project must never appear as a refresh target, since it has no import identity to match
    rows against."""
    rows = conn.execute(
        "SELECT p.id, p.project_name, pi.mode, pi.last_imported_at, pi.source_label "
        "FROM project_imports pi JOIN projects p ON p.id = pi.project_id "
        "WHERE pi.org_id = %s ORDER BY pi.last_imported_at DESC",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_project_import_mode(conn, org_id: str, project_id: str) -> str | None:
    """Looked up when refreshing -- a refresh reuses the stored mode, never re-asking (switching
    an existing import lineage between agile and waterfall mid-stream would be incoherent)."""
    row = conn.execute(
        "SELECT mode FROM project_imports WHERE project_id = %s AND org_id = %s", (project_id, org_id)
    ).fetchone()
    return row["mode"] if row else None


def record_import_lineage(conn, project_id: str, org_id: str, mode: str, source_label: str | None) -> None:
    conn.execute(
        "INSERT INTO project_imports (project_id, org_id, mode, source_label) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (project_id) DO UPDATE SET last_imported_at = now(), source_label = EXCLUDED.source_label",
        (project_id, org_id, mode, source_label),
    )


def create_project_from_import(conn, org_id: str, project_name: str) -> str:
    """The first general-purpose 'create a bare project' function in this codebase -- goes
    straight to finalized, since an import already has real content, unlike Intake's draft state
    which exists for a conversation still in progress."""
    from pmo_agents.billing.lite_store import check_lite_write
    from pmo_agents.billing.lite_policy import LiteCapability
    lite_decision = check_lite_write(conn, org_id, LiteCapability.CREATE_PROJECT)
    if lite_decision is not None and not lite_decision.allowed:
        raise ValueError(lite_decision.reason)

    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status, finalized_at) "
        "VALUES (%s, %s, 'finalized', now()) RETURNING id",
        (org_id, project_name),
    ).fetchone()
    return str(row["id"])


def upsert_backlog_item_from_import(conn, project_id: str, record: dict) -> tuple[str, bool]:
    """record: {title, description, type, effort_estimate, customer_facing, external_id}.
    scope_fit is NEVER user-mappable or reconsidered on refresh -- anything explicitly imported is
    real backlog data already, not something needing Backlog/BA's own scope-fit judgment call. A
    record with no external_id (no ID column mapped) always inserts fresh, same as tasks' own
    established fallback."""
    row = conn.execute(
        "INSERT INTO backlog_items "
        "(project_id, title, description, type, scope_fit, scope_fit_reasoning, effort_estimate, "
        "status, customer_facing, external_id, external_source) "
        "VALUES (%s, %s, %s, %s, 'confirmed_in_scope', 'Imported from an external tool.', %s, "
        "'backlog', %s, %s, 'csv_import') "
        "ON CONFLICT (project_id, external_source, external_id) WHERE external_id IS NOT NULL "
        "DO UPDATE SET title = EXCLUDED.title, description = EXCLUDED.description, "
        "type = EXCLUDED.type, effort_estimate = EXCLUDED.effort_estimate, "
        "customer_facing = EXCLUDED.customer_facing "
        "RETURNING id, (xmax = 0) AS was_created",
        (
            project_id, record["title"], record.get("description"), record.get("type"),
            record.get("effort_estimate"), bool(record.get("customer_facing")), record.get("external_id"),
        ),
    ).fetchone()
    return str(row["id"]), bool(row["was_created"])


def upsert_task_from_import(conn, project_id: str, record: dict, source_label: str | None = None) -> tuple[str, bool]:
    """Waterfall/tasks reuses connectors.tools.upsert_task_from_external directly, unmodified --
    its org_connector_id parameter is plain text with no FK, so passing the literal string
    "csv_import" in that slot is a legitimate, honest reuse of an already-idempotent function.
    Records the file (e.g. "MS Project export · 42") as the task's source."""
    task_id, created = _upsert_task_row(conn, project_id, record)
    external_id = record.get("external_id") or None
    record_task_source(
        conn, task_id, "file_import", (source_label or "File import") + (f" · {external_id}" if external_id else ""),
        external_source="csv_import", external_id=external_id or task_id,
        fields=[f for f in ("title", "owner", "status", "due_date", "planned_start_date") if f in record],
        observed_values={f: record[f] for f in ("title", "owner", "status", "due_date", "planned_start_date") if f in record},
    )
    return task_id, created


def link_imported_hierarchy(conn, project_id: str, imported: list[dict]) -> int:
    """Puts imported tasks under their parent lines, from either a parent-ID column or an outline
    level (MS Project's "Outline Level", a Smartsheet indent), in file order. imported: [{"task_id",
    "external_id", "parent_id", "outline_level"}]. Levels below the third attach to the nearest
    third-level line, so a deep plan still fits phase > deliverable > task. Returns the count linked."""
    if any(r.get("parent_id") for r in imported):
        by_external = {r["external_id"]: r["task_id"] for r in imported if r.get("external_id")}
        links = [(r["task_id"], by_external.get(r["parent_id"])) for r in imported if r.get("parent_id")]
    elif any(r.get("outline_level") for r in imported):
        levels = [r["outline_level"] for r in imported if r.get("outline_level")]
        top = min(levels)
        stack: list[tuple[int, str]] = []   # (effective level, task id)
        links = []
        for r in imported:
            if not r.get("outline_level"):
                continue
            level = min(r["outline_level"] - top + 1, 3)
            while stack and stack[-1][0] >= level:
                stack.pop()
            links.append((r["task_id"], stack[-1][1] if stack else None))
            stack.append((level, r["task_id"]))
    else:
        return 0
    linked = 0
    for task_id, parent_id in links:
        if parent_id and parent_id != task_id:
            conn.execute(
                "UPDATE tasks SET parent_task_id = %s WHERE id = %s AND project_id = %s",
                (parent_id, task_id, project_id),
            )
            linked += 1
    return linked


def _upsert_task_row(conn, project_id: str, record: dict) -> tuple[str, bool]:
    external_task = ExternalTask(
        external_id=record.get("external_id") or "",
        title=record["title"],
        owner=record.get("owner"),
        status=record.get("status") or "not_started",
        due_date=record.get("due_date"),
        planned_start_date=record.get("planned_start_date"),
    )
    if not external_task.external_id:
        # upsert_task_from_external's own ON CONFLICT is scoped to `external_id IS NOT NULL` --
        # an empty string is NOT NULL, so it would collide across every ID-less row. Route an
        # ID-less row through a plain insert instead, matching this feature's own stated
        # "no external_id mapped -> always inserts fresh" behavior.
        return _insert_task_without_identity(conn, project_id, external_task), True
    return upsert_task_from_external(conn, project_id, "csv_import", external_task, external_task.status)


def _insert_task_without_identity(conn, project_id: str, external_task: ExternalTask) -> str:
    claimed = claim_pending_for_external(conn, project_id, "csv_import", external_task, external_task.status)
    if claimed:
        return claimed
    row = conn.execute(
        "INSERT INTO tasks (project_id, title, owner, status, due_date, planned_start_date) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            project_id, external_task.title, external_task.owner, external_task.status,
            external_task.due_date, external_task.planned_start_date,
        ),
    ).fetchone()
    return str(row["id"])


def create_milestone_from_import(conn, project_id: str, record: dict) -> str:
    """Always a fresh INSERT -- project_milestones has no external-identity column (a stated v1
    gap: a re-imported milestone-flagged row creates a fresh milestone on every refresh rather
    than updating one in place)."""
    return create_milestone(
        conn, project_id, record["title"],
        target_date=record.get("due_date") or record.get("planned_start_date"),
        owner=record.get("owner"),
    )
