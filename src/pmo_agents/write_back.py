"""Writing approved changes back to a customer's own tools (Kantata, Smartsheet, ...).

Everything else in Ondatrace changes only Ondatrace's own copy of a project. This is the one path that
changes a record in someone else's tool, so it is deliberately narrow:

- Off unless switched on. An org enables write-back per tool (write_back_settings); with no row, or
  enabled=false, nothing is written.
- Always a person's decision. A change is requested with the id of the member who approved it
  (action_policy: EXTERNAL_RECORD_CHANGE is review-only), and it is written with **that member's own
  connection**, so the tool's own permissions decide what they may change. There is no shared admin key.
- Checked before writing. The record is read again first; if its current value is no longer the value
  the change was approved against, someone edited it since, and the change is refused as stale rather
  than overwriting their newer work.
- Reversible. The replaced value is kept; undo writes it back, but only while the record still holds the
  value Ondatrace wrote (otherwise it would overwrite a later edit).
- Recorded. Every change is a row in outbound_changes: tool, record, field, old and new value, note,
  approver, outcome. Each tool adapter can also leave a visible note in the tool itself (a Kantata post,
  a Smartsheet comment) so people there see what changed and why.

A tool plugs in by registering a WriteTarget for its connector type in WRITE_TARGETS.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from pmo_agents.action_policy import ActionDisposition, ActionKind, decide_action
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.tools import fetch_connector_row

MAX_ATTEMPTS = 3
_ERROR_LIMIT = 500


class WriteTarget(Protocol):
    """One outside tool, as seen through one member's connection."""

    tool: str
    # record kind -> the fields Ondatrace may change on it
    writable_fields: dict[str, frozenset[str]]

    def parse_record(self, external_id: str) -> tuple[str, str] | None:
        """(record kind, record id) for a piece of evidence this tool produced, or None."""

    def read_field(self, kind: str, record_id: str, field: str) -> Any: ...

    def write_field(self, kind: str, record_id: str, field: str, value: Any) -> None: ...

    def add_note(self, kind: str, record_id: str, text: str) -> None: ...

    def allowed_fields(self, kind: str, record_id: str) -> frozenset[str]:
        """The fields this person's own account may change on the record in the tool; empty when they
        can only view it, so Ondatrace offers nothing and says why."""


# connector_type -> factory(config, credentials) -> WriteTarget, and, for tools whose tokens expire,
# connector_type -> fresh_credentials(conn, org_id, connector_id). Filled in by each tool's module.
WRITE_TARGETS: dict[str, Callable[[dict, dict], WriteTarget]] = {}
CREDENTIAL_REFRESH: dict[str, Callable[[Any, str, str], dict]] = {}


def _register_tools() -> None:
    """Each tool's module registers itself when imported; importing them here keeps that in one place."""
    import pmo_agents.connectors.jira_write_registration  # noqa: F401


class WriteBackError(Exception):
    """A change that can't be requested or applied; the message is safe to show the member."""


@dataclass(frozen=True)
class SourceRecord:
    connector_id: str
    connector_type: str
    kind: str
    record_id: str


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


def write_back_enabled(conn, org_id: str, tool: str) -> bool:
    row = conn.execute(
        "SELECT enabled FROM write_back_settings WHERE org_id = %s AND tool = %s", (org_id, tool),
    ).fetchone()
    return bool(row and row["enabled"])


def set_write_back(conn, org_id: str, tool: str, enabled: bool, changed_by: str | None = None) -> None:
    conn.execute(
        "INSERT INTO write_back_settings (org_id, tool, enabled, changed_by) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (org_id, tool) DO UPDATE SET enabled = EXCLUDED.enabled, "
        "changed_by = EXCLUDED.changed_by, changed_at = now()",
        (org_id, tool, enabled, changed_by),
    )


def _target(connector: dict) -> WriteTarget:
    _register_tools()
    factory = WRITE_TARGETS.get(connector["connector_type"])
    if factory is None:
        raise WriteBackError("Ondatrace can't change records in this tool yet.")
    return factory(connector["config"] or {}, connector["credentials"] or {})


def target_for(conn, org_id: str, connector: dict) -> WriteTarget:
    """The tool behind one connection, with its credentials refreshed first if the tool needs that."""
    _register_tools()
    refresh = CREDENTIAL_REFRESH.get(connector["connector_type"])
    if refresh is not None:
        connector = {**connector, "credentials": refresh(conn, org_id, str(connector["id"]))}
    return _target(connector)


def record_for_evidence(conn, org_id: str, inbox_message_id: str) -> SourceRecord | None:
    """The outside record a piece of evidence came from (a Kantata milestone, a Smartsheet row), so an
    approved change can be written to exactly that record. None when the evidence didn't come from a
    tool Ondatrace can write to, or doesn't identify one record."""
    row = conn.execute(
        "SELECT m.external_id, oc.id AS connector_id, oc.connector_type "
        "FROM inbox_messages m JOIN org_connectors oc ON oc.id::text = m.external_source AND oc.org_id = m.org_id "
        "WHERE m.org_id = %s AND m.id = %s",
        (org_id, inbox_message_id),
    ).fetchone()
    _register_tools()
    if row is None or row["connector_type"] not in WRITE_TARGETS or not row["external_id"]:
        return None
    connector = fetch_connector_row(conn, org_id, str(row["connector_id"]))
    parsed = _target(connector).parse_record(row["external_id"])
    if parsed is None:
        return None
    return SourceRecord(str(row["connector_id"]), row["connector_type"], parsed[0], parsed[1])


def _member(conn, org_id: str, user_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id),
    ).fetchone() is not None


def _approvers_connection(conn, org_id: str, connector_id: str, approved_by: str) -> dict:
    connector = fetch_connector_row(conn, org_id, connector_id)
    if connector is None or not connector["enabled"]:
        raise WriteBackError("That connection is no longer available.")
    if str((connector["config"] or {}).get("owner_user_id")) != str(approved_by):
        raise WriteBackError("Changes are written with your own connection to the tool. Connect it yourself first.")
    if not _member(conn, org_id, approved_by):
        raise WriteBackError("Only a member of this organization can approve a change.")
    _register_tools()
    refresh = CREDENTIAL_REFRESH.get(connector["connector_type"])
    if refresh is not None:
        connector = {**connector, "credentials": refresh(conn, org_id, connector_id)}
    return connector


def request_change(
    conn, org_id: str, *, connector_id: str, record_kind: str, record_id: str, field: str,
    expected_old: Any, new_value: Any, approved_by: str, note: str | None = None, proposal_id: str | None = None,
) -> str:
    """Record a change a member approved, to be applied by apply_change. Raises WriteBackError when the
    org hasn't switched write-back on for the tool, the field isn't one Ondatrace may change, or the
    approver isn't writing with their own connection."""
    if decide_action(ActionKind.EXTERNAL_RECORD_CHANGE).disposition != ActionDisposition.REQUIRE_REVIEW:
        raise WriteBackError("No policy allows changing outside records.")  # guards a future policy edit
    if not approved_by:
        raise WriteBackError("A change needs the person who approved it.")
    connector = _approvers_connection(conn, org_id, connector_id, approved_by)
    target = _target(connector)
    if not write_back_enabled(conn, org_id, target.tool):
        raise WriteBackError(f"Writing changes back to {target.tool.capitalize()} is switched off for this organization.")
    if field not in target.writable_fields.get(record_kind, frozenset()):
        raise WriteBackError(f"Ondatrace can't change {field.replace('_', ' ')} on this record.")
    if expected_old == new_value:
        raise WriteBackError("That's already the current value.")
    row = conn.execute(
        "INSERT INTO outbound_changes (org_id, connector_id, tool, record_kind, record_id, field, old_value, "
        "new_value, note, proposal_id, approved_by) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s) "
        "ON CONFLICT (proposal_id, tool, record_kind, record_id, field) WHERE proposal_id IS NOT NULL DO NOTHING "
        "RETURNING id",
        (org_id, connector_id, target.tool, record_kind, str(record_id), field, _json(expected_old),
         _json(new_value), note, proposal_id, approved_by),
    ).fetchone()
    if row is None:
        raise WriteBackError("This approved change was already sent.")
    return str(row["id"])


def _locked(conn, org_id: str, change_id: str) -> dict:
    try:
        uuid.UUID(str(change_id))
    except ValueError:
        raise WriteBackError("Change not found.") from None
    row = conn.execute(
        "SELECT * FROM outbound_changes WHERE org_id = %s AND id = %s FOR UPDATE", (org_id, change_id),
    ).fetchone()
    if row is None:
        raise WriteBackError("Change not found.")
    return dict(row)


def _safe_error(exc: Exception) -> str:
    # Adapters raise ConnectorError with messages written for people; anything else is summarized.
    text = str(exc) if isinstance(exc, (ConnectorError, WriteBackError)) else f"{type(exc).__name__}"
    return text[:_ERROR_LIMIT]


def apply_change(conn, org_id: str, change_id: str) -> dict:
    """Write one requested change to the outside tool. Returns the change row with its new status:
    'applied', 'stale' (the record changed since approval; nothing was written) or 'failed' (the tool
    refused or couldn't be reached; it may be retried up to MAX_ATTEMPTS times)."""
    with conn.transaction():
        change = _locked(conn, org_id, change_id)
        if change["status"] == "applied":
            return change
        if change["status"] not in ("pending", "failed") or change["attempts"] >= MAX_ATTEMPTS:
            raise WriteBackError("This change can't be sent again.")
        connector = _approvers_connection(conn, org_id, str(change["connector_id"] or ""), str(change["approved_by"]))
        target = _target(connector)
        if not write_back_enabled(conn, org_id, target.tool):
            raise WriteBackError(f"Writing changes back to {target.tool.capitalize()} is switched off for this organization.")
        status, error = "applied", None
        try:
            current = target.read_field(change["record_kind"], change["record_id"], change["field"])
            if current != change["old_value"]:
                status = "stale"
                error = "The record changed after this was approved, so nothing was written."
            else:
                target.write_field(change["record_kind"], change["record_id"], change["field"], change["new_value"])
                if change["note"]:
                    try:
                        target.add_note(change["record_kind"], change["record_id"], change["note"])
                    except Exception as exc:  # the change itself landed; record that the note didn't
                        error = f"Changed, but the note wasn't added: {_safe_error(exc)}"
        except Exception as exc:
            status, error = "failed", _safe_error(exc)
        row = conn.execute(
            "UPDATE outbound_changes SET status = %s, error = %s, attempts = attempts + 1, "
            "applied_at = CASE WHEN %s = 'applied' THEN now() ELSE applied_at END "
            "WHERE id = %s RETURNING *",
            (status, error, status, change_id),
        ).fetchone()
        return dict(row)


def revert_change(conn, org_id: str, change_id: str, reverted_by: str) -> dict:
    """Undo an applied change by writing the old value back, with the reverting member's own connection.
    Refused when the record no longer holds the value Ondatrace wrote: someone has edited it since, and
    undoing would overwrite their edit."""
    with conn.transaction():
        change = _locked(conn, org_id, change_id)
        if change["status"] != "applied":
            raise WriteBackError("Only a change that was written can be undone.")
        connector = _approvers_connection(conn, org_id, str(change["connector_id"] or ""), reverted_by)
        target = _target(connector)
        try:
            current = target.read_field(change["record_kind"], change["record_id"], change["field"])
        except Exception as exc:
            raise WriteBackError(f"Couldn't check the record: {_safe_error(exc)}") from None
        if current != change["new_value"]:
            raise WriteBackError("Someone changed this record after Ondatrace did, so it wasn't undone.")
        try:
            target.write_field(change["record_kind"], change["record_id"], change["field"], change["old_value"])
        except Exception as exc:
            raise WriteBackError(f"The tool refused the undo: {_safe_error(exc)}") from None
        row = conn.execute(
            "UPDATE outbound_changes SET status = 'reverted', reverted_at = now(), reverted_by = %s "
            "WHERE id = %s RETURNING *",
            (reverted_by, change_id),
        ).fetchone()
        return dict(row)


def history(conn, org_id: str, tool: str, record_kind: str, record_id: str) -> list[dict]:
    """Every change Ondatrace made or tried to make to one record, newest first."""
    rows = conn.execute(
        "SELECT oc.*, u.email AS approved_by_email FROM outbound_changes oc "
        "LEFT JOIN users u ON u.id = oc.approved_by "
        "WHERE oc.org_id = %s AND oc.tool = %s AND oc.record_kind = %s AND oc.record_id = %s "
        "ORDER BY oc.created_at DESC",
        (org_id, tool, record_kind, str(record_id)),
    ).fetchall()
    return [dict(r) for r in rows]
