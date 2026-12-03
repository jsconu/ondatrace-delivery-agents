"""Manual resource/hours tracking (Phase 36) -- deterministic CRUD, no judgment call needed, since
a human fills out the creation form (mirrors schedule/tools.py's own precedent). Two distinct entry
kinds, confirmed with the user: `resource_allocations` (planned -- "this person is committed N
hours/week to this project over this date range", the data a real capacity-aware cross-project
conflict check needs) and `time_entries` (actual hours logged, a lighter timesheet-style entry this
phase stores but doesn't yet analyze -- that's Budget Tracking's job, queued separately).
"""

from __future__ import annotations


def _normalize_email(value: str | None) -> str | None:
    text = (value or "").strip().casefold()
    if not text:
        return None
    if len(text) > 320 or " " in text or text.count("@") != 1:
        raise ValueError("invalid resource email")
    local, domain = text.split("@", 1)
    if not local or not domain or "." not in domain:
        raise ValueError("invalid resource email")
    return text


def create_allocation(
    conn, project_id: str, person_name: str, hours_per_week: float, start_date, end_date=None,
    person_email: str | None = None,
) -> str:
    email = _normalize_email(person_email)
    row = conn.execute(
        "INSERT INTO resource_allocations "
        "(project_id, person_name, person_email, hours_per_week, start_date, end_date) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (project_id, person_name, email, hours_per_week, start_date, end_date),
    ).fetchone()
    return str(row["id"])


def create_time_entry(
    conn, project_id: str, person_name: str, hours: float, entry_date, notes: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO time_entries (project_id, person_name, hours, entry_date, notes) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (project_id, person_name, hours, entry_date, notes),
    ).fetchone()
    return str(row["id"])


def fetch_allocations(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM resource_allocations WHERE project_id = %s ORDER BY start_date ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_time_entries(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM time_entries WHERE project_id = %s ORDER BY entry_date DESC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_active_allocations_by_person(conn, org_id: str, as_of) -> dict[str, list[dict]]:
    """Every resource_allocations row, across ALL of an org's projects, active on `as_of` (i.e.
    start_date <= as_of AND (end_date IS NULL OR end_date >= as_of)) -- grouped by person_name.
    The one genuinely new cross-project read this feature needs; used by
    portfolio_agent.capacity_conflicts to sum a person's concurrent commitments across projects."""
    rows = conn.execute(
        "SELECT ra.*, p.project_name FROM resource_allocations ra "
        "JOIN projects p ON p.id = ra.project_id "
        "WHERE p.org_id = %s AND ra.start_date <= %s "
        "AND (ra.end_date IS NULL OR ra.end_date >= %s)",
        (org_id, as_of, as_of),
    ).fetchall()
    grouped: dict[str, list[dict]] = {}
    for raw in rows:
        row = dict(raw)
        email = _normalize_email(row.get("person_email")) if row.get("person_email") else None
        normalized_name = " ".join((row.get("person_name") or "").split()).casefold()
        identity = f"email:{email}" if email else f"name:{normalized_name}"
        row["person_identity_key"] = identity
        grouped.setdefault(identity, []).append(row)
    # Preserve legacy name-only dictionary keys; email-backed identities are disambiguated.
    # One email can arrive with different display names from different sources. Pick a stable,
    # human-readable label rather than whichever row PostgreSQL happened to return first.
    out: dict[str, list[dict]] = {}
    for identity, allocations in grouped.items():
        names = [" ".join((a.get("person_name") or "").split()) for a in allocations if a.get("person_name")]
        label = min(names, key=lambda value: (len(value), value.casefold())) if names else identity
        key = label if identity.startswith("name:") else f"{label} <{identity[6:]}>"
        out[key] = allocations
    return out
