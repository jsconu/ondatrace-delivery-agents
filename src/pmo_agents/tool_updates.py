"""Whether an approved change can also update the outside tool its task came from, and doing it.

When someone accepts a suggestion about a task that came from a tool (a Jira issue), the approval
offers "Also update PLAT-12 in Jira". What it offers depends on the person, not just the org:

- offer:        write-back is on for the tool, the person has connected their own account, and the
                tool says they may change that field -> a ticked "Also update ... in Jira" box.
- connect:      they haven't connected their own account yet -> a link to do it (two clicks).
- view_only:    their account can only view the record, or can't change that field -> a plain note
                that Ondatrace can't change it there for them. The tool's own permissions decide.
- unsupported:  the tool has no such field (Jira has no standard start date) -> a note that the
                change stays in Ondatrace.

Nothing is offered when the task didn't come from a tool or the org hasn't switched write-back on.
The writing itself goes through write_back (approver's own connection, stale check, undo, record).
Tools plug in through TOOLS; Jira is the first.

What a person may change is asked of the tool once per project and remembered on their connection for
PERMISSIONS_FOR, so Today doesn't call the tool for every card.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from pmo_agents import jira_import, write_back
from pmo_agents.connectors.errors import ConnectorError

PERMISSIONS_FOR = timedelta(hours=6)
FIELD_LABELS = {"due_date": "due date", "status": "status", "owner": "owner", "title": "title",
                "planned_start_date": "start date"}


@dataclass(frozen=True)
class ToolUpdate:
    state: str            # offer | connect | view_only | unsupported
    tool: str             # "Jira"
    record: str           # "PLAT-12"
    message: str
    connect_url: str | None = None
    connector_id: str | None = None


@dataclass(frozen=True)
class _Tool:
    write_tool: str                     # write_back's tool name (write_back_settings.tool)
    label: str
    record_kind: str
    unsupported: dict[str, str]         # field -> why it stays in Ondatrace


TOOLS = {
    jira_import.PROJECT_TYPE: _Tool("jira", "Jira", "issue", {
        "planned_start_date": "Jira has no standard start-date field, so this change stays in Ondatrace.",
    }),
}


def _source(conn, org_id: str, proposal: dict) -> tuple[_Tool, dict, str] | None:
    """(tool, the task's source connector, the record id there) for a task proposal from a tool."""
    if proposal.get("target_type") != "task" or not proposal.get("target_id"):
        return None
    row = conn.execute(
        "SELECT t.external_id, oc.connector_type, oc.config FROM tasks t "
        "JOIN projects p ON p.id = t.project_id AND p.org_id = %s "
        "JOIN org_connectors oc ON oc.id::text = t.external_source AND oc.org_id = p.org_id "
        "WHERE t.id = %s AND t.external_id IS NOT NULL",
        (org_id, str(proposal["target_id"])),
    ).fetchone()
    if row is None or row["connector_type"] not in TOOLS:
        return None
    return TOOLS[row["connector_type"]], dict(row["config"] or {}), row["external_id"]


def _allowed_fields(conn, org_id: str, connection: dict, record_id: str, now: datetime) -> frozenset[str] | None:
    """What the person may change on the record, from the tool, remembered per project. None when
    the tool couldn't be asked (the write itself will then report what happens)."""
    project = record_id.rsplit("-", 1)[0]
    cached = ((connection["config"] or {}).get("permissions") or {}).get(project)
    if cached and now - datetime.fromisoformat(cached["checked_at"]) < PERMISSIONS_FOR:
        return frozenset(cached["fields"])
    try:
        fields = write_back.target_for(conn, org_id, connection).allowed_fields("issue", record_id)
    except (ConnectorError, write_back.WriteBackError):
        return None
    conn.execute(
        "UPDATE org_connectors SET config = jsonb_set(config, '{permissions}', "
        "coalesce(config->'permissions', '{}'::jsonb) || %s) WHERE id = %s",
        (Jsonb({project: {"fields": sorted(fields), "checked_at": now.isoformat()}}), connection["id"]),
    )
    return fields


def option_for(conn, org_id: str, user_id: str, proposal: dict, now: datetime | None = None) -> ToolUpdate | None:
    found = _source(conn, org_id, proposal)
    if found is None:
        return None
    tool, config, record = found
    if not write_back.write_back_enabled(conn, org_id, tool.write_tool):
        return None
    field = proposal.get("field_name")
    label = FIELD_LABELS.get(field, (field or "").replace("_", " "))
    if field in tool.unsupported:
        return ToolUpdate("unsupported", tool.label, record, tool.unsupported[field])
    connection = jira_import.personal_connection(conn, org_id, user_id, config.get("site_url", ""))
    if connection is None:
        return ToolUpdate("connect", tool.label, record,
                          f"Connect your own {tool.label} account to also update {record} in {tool.label}.",
                          connect_url=f"/orgs/{org_id}/sources/jira/connect-mine")
    allowed = _allowed_fields(conn, org_id, connection, record, now or datetime.now(timezone.utc))
    if allowed is not None and not allowed:
        return ToolUpdate("view_only", tool.label, record,
                          f"Your {tool.label} account can view {record} but can't change it, so Ondatrace can't "
                          f"update {tool.label} for you. This change stays in Ondatrace.")
    if allowed is not None and field not in allowed:
        return ToolUpdate("view_only", tool.label, record,
                          f"Your {tool.label} account can't change the {label} on {record}, so this change stays "
                          "in Ondatrace.")
    return ToolUpdate("offer", tool.label, record, f"Also update {record} in {tool.label}",
                      connector_id=str(connection["id"]))


def send(conn, org_id: str, user: dict, proposal: dict, option: ToolUpdate) -> dict:
    """Write an accepted proposal's change to the tool through write_back; returns the change row
    (status applied, stale or failed). A comment on the record says what changed, who approved it, why."""
    field = proposal["field_name"]
    label = FIELD_LABELS.get(field, field)
    note = (f"Ondatrace changed the {label} from {proposal.get('current_value') or 'nothing'} to "
            f"{proposal.get('proposed_value') or 'nothing'}, approved by {user.get('email')}.")
    if proposal.get("rationale"):
        note += f"\nWhy: {proposal['rationale']}"
    change_id = write_back.request_change(
        conn, org_id, connector_id=option.connector_id, record_kind=TOOLS[jira_import.PROJECT_TYPE].record_kind,
        record_id=option.record, field=field, expected_old=proposal.get("current_value"),
        new_value=proposal.get("proposed_value"), approved_by=str(user["id"]), note=note,
        proposal_id=str(proposal["id"]),
    )
    return write_back.apply_change(conn, org_id, change_id)
