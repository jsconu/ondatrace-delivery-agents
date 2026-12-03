import functools
from dataclasses import dataclass

import psycopg


class EntitlementError(Exception):
    def __init__(self, org_id: str, agent_name: str, reason: str):
        self.org_id = org_id
        self.agent_name = agent_name
        self.reason = reason
        super().__init__(
            f"org {org_id} is not entitled to run agent {agent_name!r}: {reason}"
        )


@dataclass
class OrgEntitlement:
    org_id: str
    agent_name: str
    enabled: bool
    tier: str


def check_entitlement(conn: psycopg.Connection, org_id: str, agent_name: str) -> OrgEntitlement:
    """Fail CLOSED: raises EntitlementError unless a row exists AND enabled=true.

    A missing row is treated identically to enabled=false — an org needs an explicit
    entitlement row for every agent it may use; there is no implicit default access.
    """
    row = conn.execute(
        "SELECT org_id, agent_name, enabled, tier FROM org_entitlements "
        "WHERE org_id = %s AND agent_name = %s",
        (org_id, agent_name),
    ).fetchone()
    if row is None:
        raise EntitlementError(org_id, agent_name, "no entitlement record")
    if not row["enabled"]:
        raise EntitlementError(org_id, agent_name, "entitlement disabled")
    return OrgEntitlement(
        org_id=str(row["org_id"]),
        agent_name=row["agent_name"],
        enabled=row["enabled"],
        tier=row["tier"],
    )


def require_entitlement(agent_name: str):
    """Decorator factory for agent entry points.

    The wrapped function's signature must start `(conn, org_id, ...)`. On success, injects
    an `entitlement=` kwarg with the resolved OrgEntitlement. Every future agent reuses this
    same decorator with its own `agent_name` — no new mechanism required per agent.
    """

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(conn, org_id, *args, **kwargs):
            entitlement = check_entitlement(conn, org_id, agent_name)
            return fn(conn, org_id, *args, entitlement=entitlement, **kwargs)

        return wrapper

    return decorator


def grant_entitlement(
    conn: psycopg.Connection, org_id: str, agent_name: str, tier: str = "standard"
) -> None:
    """Test/seed helper — upserts an enabled entitlement row."""
    conn.execute(
        "INSERT INTO org_entitlements (org_id, agent_name, enabled, tier) "
        "VALUES (%s, %s, true, %s) "
        "ON CONFLICT (org_id, agent_name) DO UPDATE SET enabled = true, tier = EXCLUDED.tier",
        (org_id, agent_name, tier),
    )


def revoke_entitlement(conn: psycopg.Connection, org_id: str, agent_name: str) -> None:
    """Soft-disable, mirrors grant_entitlement's own upsert shape exactly (Phase 40) -- never
    deletes the row, just as no other 'disable' function in this codebase deletes
    (mark_notification_read, reject_pending_task_update, etc. all flip a status/boolean in place)."""
    conn.execute(
        "INSERT INTO org_entitlements (org_id, agent_name, enabled) VALUES (%s, %s, false) "
        "ON CONFLICT (org_id, agent_name) DO UPDATE SET enabled = false",
        (org_id, agent_name),
    )
