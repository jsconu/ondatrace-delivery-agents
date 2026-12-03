"""Which named customers may use Ondatrace through an AI assistant.

The pilot keeps the global `mcp` feature paused (pmo_agents/pilot_scope.py). Pausing it for everyone and then
unpausing it for a partner would open it for every customer, so this module adds a named list instead: an
operator enables one organization at a time, with its own settings, and can switch it off again at once.

- While `mcp` is paused, an organization may use assistants only when it has an active row in mcp_rollout_orgs
  (not disabled, not expired). When `mcp` is not paused, everyone may and the rows are ignored.
- Read-first: a row allows reading only until its operator also sets allow_suggest, whatever the person
  approved, so suggestions are a separate decision for each customer.
- Switching an organization off takes effect on the very next request: the tokens are still valid but no longer
  honoured, and `revoke_grants=True` also ends every connection so that turning it back on needs a fresh,
  deliberate approval.
- Every change is written to mcp_rollout_log with who did it.

Enforcement is in mcp_auth.py (token issue and every bearer request), webapp/routes/mcp_sign_in.py (who can
approve a connection) and mcp_server.py (each tool call). Nothing here reaches into project data.
"""
from __future__ import annotations

import json
from datetime import datetime

from pmo_agents import pilot_scope


def _active_clause(alias: str = "r") -> str:
    return f"{alias}.disabled_at IS NULL AND ({alias}.expires_at IS NULL OR {alias}.expires_at > now())"


def active_row(conn, org_id: str) -> dict | None:
    row = conn.execute(
        f"SELECT r.* FROM mcp_rollout_orgs r WHERE r.org_id = %s AND {_active_clause()}", (str(org_id),)
    ).fetchone()
    return dict(row) if row else None


def _person_ok(row: dict, user_id: str | None) -> bool:
    designated = row.get("allowed_user_ids")
    return designated is None or user_id is None or str(user_id) in {str(u) for u in designated}


def _verified_lite_owner(conn, org_id: str, user_id: str | None) -> bool:
    """Explicitly enabled verified owner; never grants org-wide anonymous access."""
    from pmo_agents.config import settings
    if not settings.mcp_lite_access_enabled or user_id is None:
        return False
    from pmo_agents.plan import plan_for
    if not plan_for(conn, org_id).is_free:
        return False
    # An operator's explicit disabled/revoked rollout row overrides the
    # public Lite allowance, including expired rows.
    if conn.execute("SELECT 1 FROM mcp_rollout_orgs WHERE org_id=%s", (org_id,)).fetchone():
        return False
    return conn.execute(
        "SELECT 1 FROM user_orgs uo JOIN users u ON u.id=uo.user_id "
        "WHERE uo.org_id=%s AND uo.user_id=%s AND uo.is_owner "
        "AND u.email_verified_at IS NOT NULL",
        (org_id, user_id),
    ).fetchone() is not None


def org_allowed(conn, org_id: str, user_id: str | None = None) -> bool:
    """May this organization (and, when given, this person in it) use assistants right now? A row with
    designated users admits only them."""
    if not pilot_scope.paused("mcp"):
        return True
    row = active_row(conn, org_id)
    if row is not None:
        return _person_ok(row, user_id)
    return _verified_lite_owner(conn, org_id, user_id)


def permitted_scopes(conn, org_id: str, scopes: list[str], user_id: str | None = None) -> list[str]:
    """The scopes an assistant may really use in this organization: the granted ones, less `suggest` until the
    customer's rollout row allows it, and `decide` unless approving from an assistant is switched on for this deployment.
    Only trims; never adds."""
    from pmo_agents.config import settings
    if not settings.mcp_decide_enabled:
        scopes = [s for s in scopes if s != "decide"]
    if not pilot_scope.paused("mcp"):
        return list(scopes)
    row = active_row(conn, org_id)
    if row is None:
        # Lite needs Suggest for strictly private evidence writes. Server-side
        # Lite MCP write allowlist remains authoritative.
        return [s for s in scopes if s in ("read", "suggest")] if _verified_lite_owner(conn, org_id, user_id) else []
    if not _person_ok(row, user_id):
        return []
    return [s for s in scopes if s != "suggest" or row["allow_suggest"]]


def any_active(conn) -> bool:
    return conn.execute(
        f"SELECT 1 FROM mcp_rollout_orgs r WHERE {_active_clause()} LIMIT 1"
    ).fetchone() is not None


def allowed_orgs_for_user(conn, user_id: str) -> list[dict]:
    """The organizations a person belongs to that may connect an assistant right now."""
    rows = conn.execute(
        "SELECT o.id, o.name FROM user_orgs uo JOIN orgs o ON o.id = uo.org_id WHERE uo.user_id = %s ORDER BY o.name",
        (str(user_id),),
    ).fetchall()
    return [dict(r) for r in rows if org_allowed(conn, str(r["id"]), str(user_id))]


def _log(conn, org_id: str, actor: str, action: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO mcp_rollout_log (org_id, actor, action, detail) VALUES (%s, %s, %s, %s::jsonb)",
        (str(org_id), actor, action, json.dumps(detail, default=str)),
    )


def enable_org(conn, org_id: str, actor: str, *, allow_suggest: bool = False, note: str | None = None,
               expires_at: datetime | None = None, allowed_user_ids: list[str] | None = None) -> dict:
    """Enable (or change the settings of) one named customer. Raises ValueError for an unknown organization."""
    actor = (actor or "").strip()
    if not actor:
        raise ValueError("Say who is making this change.")
    if conn.execute("SELECT 1 FROM orgs WHERE id = %s", (str(org_id),)).fetchone() is None:
        raise ValueError("No such organization.")
    designated = None
    if allowed_user_ids is not None:
        designated = [str(u) for u in allowed_user_ids]
        members = {str(r["user_id"]) for r in conn.execute(
            "SELECT user_id FROM user_orgs WHERE org_id = %s", (str(org_id),)).fetchall()}
        if not designated or any(u not in members for u in designated):
            raise ValueError("Designated users must be a non-empty list of members of that organization.")
    existing = conn.execute("SELECT 1 FROM mcp_rollout_orgs WHERE org_id = %s", (str(org_id),)).fetchone()
    conn.execute(
        "INSERT INTO mcp_rollout_orgs (org_id, enabled_by, note, allow_suggest, expires_at, allowed_user_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s::uuid[]) "
        "ON CONFLICT (org_id) DO UPDATE SET enabled_by = EXCLUDED.enabled_by, enabled_at = now(), "
        "note = EXCLUDED.note, allow_suggest = EXCLUDED.allow_suggest, expires_at = EXCLUDED.expires_at, "
        "allowed_user_ids = EXCLUDED.allowed_user_ids, disabled_at = NULL, disabled_reason = NULL",
        (str(org_id), actor, (note or "").strip()[:500] or None, bool(allow_suggest), expires_at, designated),
    )
    _log(conn, org_id, actor, "update" if existing else "enable",
         {"allow_suggest": bool(allow_suggest), "expires_at": expires_at, "note": (note or "")[:500],
          "designated_users": len(designated) if designated is not None else None})
    return active_row(conn, org_id) or {}


def disable_org(conn, org_id: str, actor: str, *, reason: str = "", revoke_grants: bool = False) -> bool:
    """Switch one customer off. Returns False when it wasn't enabled. With revoke_grants every assistant
    connection in that organization is ended too."""
    actor = (actor or "").strip()
    if not actor:
        raise ValueError("Say who is making this change.")
    changed = conn.execute(
        "UPDATE mcp_rollout_orgs SET disabled_at = now(), disabled_reason = %s WHERE org_id = %s AND disabled_at IS NULL "
        "RETURNING 1", ((reason or "").strip()[:500] or None, str(org_id)),
    ).fetchone() is not None
    revoked = 0
    if revoke_grants:
        from pmo_agents.mcp_auth import revoke_grant
        for grant in conn.execute(
            "SELECT id FROM mcp_grants WHERE org_id = %s AND revoked_at IS NULL", (str(org_id),)
        ).fetchall():
            revoked += bool(revoke_grant(conn, str(grant["id"])))
    if changed or revoked:
        _log(conn, org_id, actor, "disable", {"reason": (reason or "")[:500], "grants_revoked": revoked})
    return changed


def list_rollout(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT r.*, o.name AS org_name, "
        f"({_active_clause()}) AS active, "
        "(SELECT count(*) FROM mcp_grants g WHERE g.org_id = r.org_id AND g.revoked_at IS NULL) AS live_grants "
        "FROM mcp_rollout_orgs r JOIN orgs o ON o.id = r.org_id ORDER BY o.name"
    ).fetchall()
    return [dict(r) for r in rows]


def history(conn, org_id: str, limit: int = 50) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT occurred_at, actor, action, detail FROM mcp_rollout_log WHERE org_id = %s ORDER BY id DESC LIMIT %s",
        (str(org_id), limit),
    ).fetchall()]
