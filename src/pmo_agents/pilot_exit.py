"""Ending a pilot: export an organization's data, then delete it and prove nothing is left.

Operators run these through the CLI (`webapp.cli export-org`, `webapp.cli delete-org`); the steps
are in docs/pilot_exit.md.

- export_org: every row the organization owns -- tables with an org_id, tables hanging off its
  projects (project_id) and off its tasks (task_id) -- as JSON-ready dicts. Connection secrets
  (tokens, credentials, password and two-factor fields) are left out: the export is for the
  customer, and those would only let someone act as their accounts.
- delete_org: deletes the organization (every table referencing it cascades), removes member
  accounts that belong to no other organization, and returns a per-table count of anything still
  left, which must be empty.
"""

from __future__ import annotations

import re

_SECRET_COLUMN = re.compile(r"(token|secret|credential|password|totp)", re.IGNORECASE)


def _tables_with(conn, column: str) -> list[str]:
    return [
        r["table_name"] for r in conn.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = %s ORDER BY table_name",
            (column,),
        ).fetchall()
    ]


def _rows(conn, table: str, where: str, params: tuple) -> list[dict]:
    rows = conn.execute(f'SELECT * FROM "{table}" WHERE {where}', params).fetchall()  # noqa: S608 -- names from information_schema
    return [{k: v for k, v in dict(r).items() if not _SECRET_COLUMN.search(k)} for r in rows]


def export_org(conn, org_id: str) -> dict:
    org = conn.execute("SELECT * FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if org is None:
        raise ValueError("no such organization")
    project_ids = [str(r["id"]) for r in conn.execute("SELECT id FROM projects WHERE org_id = %s", (org_id,)).fetchall()]
    task_ids = [
        str(r["id"]) for r in conn.execute("SELECT id FROM tasks WHERE project_id = ANY(%s::uuid[])", (project_ids,)).fetchall()
    ] if project_ids else []
    tables: dict[str, list[dict]] = {}
    for table in _tables_with(conn, "org_id"):
        if table != "orgs":
            tables[table] = _rows(conn, table, "org_id = %s", (org_id,))
    for table in _tables_with(conn, "project_id"):
        if table not in tables and project_ids:
            tables[table] = _rows(conn, table, "project_id = ANY(%s::uuid[])", (project_ids,))
    for table in _tables_with(conn, "task_id"):
        if table not in tables and task_ids:
            tables[table] = _rows(conn, table, "task_id = ANY(%s::uuid[])", (task_ids,))
    members = conn.execute(
        "SELECT u.email, uo.is_owner, uo.can_access_portfolio, uo.can_access_projects, uo.created_at "
        "FROM user_orgs uo JOIN users u ON u.id = uo.user_id WHERE uo.org_id = %s ORDER BY u.email",
        (org_id,),
    ).fetchall()
    return {
        "organization": {k: v for k, v in dict(org).items() if not _SECRET_COLUMN.search(k)},
        "members": [dict(m) for m in members],
        "tables": {name: rows for name, rows in tables.items() if rows},
    }


def delete_org(conn, org_id: str) -> dict:
    """Returns {"deleted_users": [...], "left_over": {table: count}}; left_over must be empty."""
    member_ids = [
        str(r["user_id"]) for r in conn.execute("SELECT user_id FROM user_orgs WHERE org_id = %s", (org_id,)).fetchall()
    ]
    deleted = conn.execute("DELETE FROM orgs WHERE id = %s", (org_id,)).rowcount
    if not deleted:
        raise ValueError("no such organization")
    # Members who now belong to no organization (and aren't Ondatrace operators) are removed too;
    # their sessions, connections and personal data cascade with them.
    gone = [
        r["email"] for r in conn.execute(
            "DELETE FROM users u WHERE u.id = ANY(%s::uuid[]) AND NOT u.is_operator "
            "AND NOT EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.user_id = u.id) RETURNING u.email",
            (member_ids,),
        ).fetchall()
    ] if member_ids else []
    left_over = {}
    for table in _tables_with(conn, "org_id"):
        n = conn.execute(f'SELECT count(*) AS n FROM "{table}" WHERE org_id = %s', (org_id,)).fetchone()["n"]  # noqa: S608
        if n:
            left_over[table] = n
    return {"deleted_users": gone, "left_over": left_over}
