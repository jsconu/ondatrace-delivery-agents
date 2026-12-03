"""Which organization a person's own email or calendar is read into (migration 149).

A personal connection belongs to a person, not an organization. Someone in exactly one organization is read into it
automatically. Someone in several must choose, because the worker won't guess where their mail belongs: until they
do, nothing reads it (source_freshness reports "paused"). The choice is per connection and only counts while the
person is still a member of the chosen organization.
"""
from __future__ import annotations

TABLES = {"email": "user_email_connections", "calendar": "user_calendar_connections"}

# Used inside the worker's scope query and by source_freshness, so both apply the same rule. `c` is the connection
# row and `uo` the candidate membership; the kind is the first query parameter after this fragment's position.
ELIGIBLE_ORG_SQL = (
    "((SELECT count(*) FROM user_orgs u2 WHERE u2.user_id = c.user_id) = 1 "
    " OR EXISTS (SELECT 1 FROM personal_source_orgs p WHERE p.connection_kind = %s "
    "            AND p.connection_id = c.id AND p.org_id = uo.org_id))"
)


def choose(conn, kind: str, connection_id: str, user_id: str, org_id: str) -> None:
    """Read this person's own connection into org_id. Raises PermissionError when the connection isn't theirs or they
    aren't a member of org_id (callers return the same answer as for a missing connection)."""
    table = TABLES[kind]
    owned = conn.execute(f"SELECT 1 FROM {table} WHERE id = %s AND user_id = %s",
                         (connection_id, user_id)).fetchone()
    member = conn.execute("SELECT 1 FROM user_orgs WHERE user_id = %s AND org_id = %s", (user_id, org_id)).fetchone()
    if owned is None or member is None:
        raise PermissionError("Connection not found.")
    conn.execute(
        "INSERT INTO personal_source_orgs (connection_kind, connection_id, org_id, chosen_by) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (connection_kind, connection_id) DO UPDATE SET org_id = EXCLUDED.org_id, "
        "chosen_by = EXCLUDED.chosen_by, chosen_at = now()",
        (kind, connection_id, org_id, user_id))


def reading_orgs(conn, connection_ids: list[str]) -> dict[str, dict | None]:
    """connection id -> {"org_id", "org_name"} it is read into, or None when nothing reads it (several organizations,
    no current choice). Connections not found are left out."""
    if not connection_ids:
        return {}
    out: dict[str, dict | None] = {}
    for kind, table in TABLES.items():
        rows = conn.execute(
            f"SELECT c.id, uo.org_id, o.name FROM {table} c "
            "LEFT JOIN user_orgs uo ON uo.user_id = c.user_id AND " + ELIGIBLE_ORG_SQL + " "
            "LEFT JOIN orgs o ON o.id = uo.org_id WHERE c.id = ANY(%s::uuid[])",
            (kind, list(connection_ids))).fetchall()
        for r in rows:
            out[str(r["id"])] = {"org_id": str(r["org_id"]), "org_name": r["name"]} if r["org_id"] else None
    return out
