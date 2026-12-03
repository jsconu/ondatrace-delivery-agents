"""Users, org membership, per-member area-access toggles, and site-wide operator grants -- the
biggest real cluster in the original queries.py, and the one with the most internal cross-calls
(create_user/grant_org_access/add_existing_user_to_org all funnel through
_add_user_to_org_with_owner_fallback; remove/demote both funnel through count_org_owners)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone

from pmo_agents import invitations
from pmo_agents.billing import seats
from pmo_agents.invitations import open_invitation_email as pending_invite_email  # noqa: F401  (re-export)
from pmo_agents.invitations import waiting as list_pending_org_member_invites  # noqa: F401  (re-export)


def get_user_by_email(conn, email: str) -> dict | None:
    row = conn.execute(
        "SELECT id, email, password_hash FROM users WHERE lower(email) = lower(%s)", (email,)
    ).fetchone()
    return dict(row) if row else None


def set_user_password(conn, user_id: str, password_hash: str) -> None:
    conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))


def _add_user_to_org_with_owner_fallback(conn, user_id: str, org_id: str) -> None:
    """The ONE place a fresh user_orgs grant is ever inserted -- used by both create_user and
    grant_org_access, so neither self-service signup nor a CLI-granted org can ever land ownerless.
    The first-ever grant for a given org automatically becomes its Owner; every grant after that is
    a plain Member (both area-access toggles still default true via the column itself)."""
    has_owner = conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id = %s AND is_owner = true", (org_id,)
    ).fetchone()
    conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (user_id, org_id, has_owner is None),
    )


def create_user(conn, email: str, password_hash: str, org_ids: list[str]) -> dict:
    user_row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id, email",
        (email, password_hash),
    ).fetchone()
    user_id = str(user_row["id"])
    for org_id in org_ids:
        _add_user_to_org_with_owner_fallback(conn, user_id, org_id)
    return {"user_id": user_id, "email": user_row["email"], "org_ids": org_ids}


def set_user_role(conn, user_id: str, role_category: str) -> None:
    conn.execute("UPDATE users SET role_category = %s WHERE id = %s", (role_category, user_id))


def grant_org_access(conn, email: str, org_id: str) -> dict:
    user = get_user_by_email(conn, email)
    if user is None:
        raise ValueError(f"no user found with email {email!r}")
    _add_user_to_org_with_owner_fallback(conn, str(user["id"]), org_id)
    return {"user_id": str(user["id"]), "org_id": org_id, "granted": True}


def list_org_members(conn, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT u.id AS user_id, u.email, uo.is_owner, uo.is_admin, uo.can_access_portfolio, uo.can_access_projects, "
        "uo.work_role, uo.leader_requested_at, uo.created_at AS joined_at FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s ORDER BY uo.created_at",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_org_membership(conn, org_id: str, user_id: str) -> dict | None:
    row = conn.execute(
        "SELECT is_owner, is_admin, can_access_portfolio, can_access_projects "
        "FROM user_orgs WHERE org_id = %s AND user_id = %s",
        (org_id, user_id),
    ).fetchone()
    return dict(row) if row else None


ORG_MEMBERSHIP_EVENT_TYPES = {
    "member_added", "member_removed", "admin_granted", "admin_revoked",
    "owner_granted", "owner_revoked", "area_access_changed", "leader_granted", "leader_revoked",
}


def record_org_membership_event(
    conn, org_id: str, *, subject_user_id: str, actor_user_id: str, event_type: str,
    can_access_portfolio: bool | None = None, can_access_projects: bool | None = None,
) -> None:
    if event_type not in ORG_MEMBERSHIP_EVENT_TYPES:
        raise ValueError("invalid organization membership event")
    conn.execute(
        """INSERT INTO org_membership_events
           (org_id,subject_user_id,actor_user_id,event_type,can_access_portfolio,can_access_projects)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (org_id, subject_user_id, actor_user_id, event_type,
         can_access_portfolio, can_access_projects),
    )


def list_org_membership_events(conn, org_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        """SELECT e.*, su.email AS subject_email, au.email AS actor_email
           FROM org_membership_events e
           LEFT JOIN users su ON su.id=e.subject_user_id
           LEFT JOIN users au ON au.id=e.actor_user_id
           WHERE e.org_id=%s ORDER BY e.occurred_at DESC,e.id DESC LIMIT %s""",
        (org_id, max(1, min(limit, 200))),
    ).fetchall()
    return [dict(r) for r in rows]


def count_org_owners(conn, org_id: str) -> int:
    row = conn.execute(
        "SELECT count(*) AS n FROM user_orgs WHERE org_id = %s AND is_owner = true", (org_id,)
    ).fetchone()
    return row["n"]


def create_org_member_invite(conn, org_id: str, email: str, invited_by: str) -> dict:
    """Create or replace one active invite for a brand-new account.

    Existing users must go through add_existing_user_to_org so accepting an invite can never
    silently attach an already-established account to a new organization.
    """
    email = email.strip()
    if not email:
        raise ValueError("Enter an email address.")
    if get_user_by_email(conn, email) is not None:
        raise ValueError("That email already has an Ondatrace account -- add the existing member instead.")
    seats.check_room_for(conn, org_id, email)  # SeatLimitReached is a ValueError, shown the same way
    conn.execute(
        "DELETE FROM org_member_invites WHERE org_id=%s AND lower(email)=lower(%s) AND accepted_at IS NULL",
        (org_id, email),
    )
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = conn.execute(
        """INSERT INTO org_member_invites(org_id,email,token_hash,invited_by,expires_at)
           VALUES(%s,%s,%s,%s,%s) RETURNING id,expires_at""",
        (org_id, email, token_hash, invited_by, datetime.now(timezone.utc) + invitations.LIFETIME),
    ).fetchone()
    return {"invite_id": str(row["id"]), "email": email, "token": token, "expires_at": row["expires_at"]}


def accept_org_member_invite(conn, token: str, password_hash: str) -> dict:
    """Consume one invite and create a plain Member. Never grants Admin or Owner."""
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    invite = conn.execute(
        """SELECT id,org_id,email,invited_by FROM org_member_invites
           WHERE token_hash=%s AND """ + invitations.open_sql() + """
           FOR UPDATE""",
        (token_hash,),
    ).fetchone()
    if invite is None:
        raise ValueError("That invitation is invalid or has expired.")
    if get_user_by_email(conn, invite["email"]) is not None:
        raise ValueError("An account now exists for that email. Ask the organization admin to add it directly.")

    user = create_user(conn, invite["email"], password_hash, [])
    conn.execute(
        """INSERT INTO user_orgs(user_id,org_id,is_owner,is_admin)
           VALUES(%s,%s,false,false)""",
        (user["user_id"], invite["org_id"]),
    )
    conn.execute(
        "UPDATE org_member_invites SET accepted_at=now() WHERE id=%s",
        (invite["id"],),
    )
    return {
        "user_id": user["user_id"],
        "email": invite["email"],
        "org_id": str(invite["org_id"]),
        "invited_by": str(invite["invited_by"]),
    }


def add_existing_user_to_org(conn, org_id: str, email: str) -> dict:
    """Always adds as a plain Member -- by the time this route's Owner gate lets a caller in, the
    org definitely already has an Owner, so _add_user_to_org_with_owner_fallback's own
    first-grant-becomes-owner branch is never actually relevant here, just reused for the insert
    itself. Raises ValueError for an unknown email -- inviting a brand-new person who doesn't have
    a pmo-agents account yet stays a separate, unbuilt feature (an operator-run
    `python -m webapp.cli create-user` for now), stated plainly in the page copy, not hidden.

    Also raises ValueError if the account already belongs to a DIFFERENT org -- a soft,
    customer-facing enforcement of "one org per account" (this is the one normal-usage path that
    could otherwise put someone in two orgs; self-service signup always creates exactly one new
    org per new account, so it can never violate this on its own). Re-adding someone who's already
    a member of THIS SAME org is unaffected -- still a safe no-op via the fallback's own ON
    CONFLICT DO NOTHING. Deliberately not a database constraint and deliberately not enforced on
    the operator CLI (create-user/grant-org) -- that tooling's own existing multi-org support
    (e.g. a pilot account spun up across a few demo orgs for internal testing) stays intact."""
    user = get_user_by_email(conn, email)
    if user is None:
        raise ValueError(f"no user found with email {email!r} -- they need a pmo-agents account first")
    existing = conn.execute(
        "SELECT 1 FROM user_orgs WHERE user_id = %s AND org_id != %s", (user["id"], org_id)
    ).fetchone()
    if existing is not None:
        raise ValueError(f"{email} already belongs to a different organization -- each account is limited to one org")
    already_here = conn.execute(
        "SELECT 1 FROM user_orgs WHERE user_id = %s AND org_id = %s", (user["id"], org_id)
    ).fetchone() is not None
    if not already_here:
        seats.check_room_for(conn, org_id, email)
    _add_user_to_org_with_owner_fallback(conn, str(user["id"]), org_id)
    return {"user_id": str(user["id"]), "org_id": org_id, "added": not already_here}


def remove_org_member(conn, org_id: str, user_id: str) -> dict:
    """Fails closed if the target is the org's only Owner -- never leaves an org ownerless. A
    plain Member can always be removed freely."""
    row = conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id)
    ).fetchone()
    if row is None:
        return {"removed": False, "error": "That person isn't a member of this org."}
    if row["is_owner"] and count_org_owners(conn, org_id) <= 1:
        return {"removed": False, "error": "Can't remove the only Owner -- promote someone else first."}
    conn.execute("DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id))
    return {"removed": True, "error": None}


def set_org_member_owner_flag(conn, org_id: str, user_id: str, is_owner: bool) -> dict:
    """Promote (is_owner=True) always succeeds. Demote (is_owner=False) fails closed the same way
    remove_org_member does, if the target is the sole remaining Owner."""
    if not is_owner:
        row = conn.execute(
            "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id)
        ).fetchone()
        if row is None:
            return {"updated": False, "error": "That person isn't a member of this org."}
        if row["is_owner"] and count_org_owners(conn, org_id) <= 1:
            return {"updated": False, "error": "Can't demote the only Owner -- promote someone else first."}
    result = conn.execute(
        "UPDATE user_orgs SET is_owner = %s, is_admin = CASE WHEN %s THEN false ELSE is_admin END "
        "WHERE org_id = %s AND user_id = %s",
        (is_owner, is_owner, org_id, user_id),
    )
    if result.rowcount == 0:
        return {"updated": False, "error": "That person isn't a member of this org."}
    from pmo_agents.pilot_setup import account_access_changed
    account_access_changed(conn, org_id, user_id)
    return {"updated": True, "error": None}


def set_org_member_admin_flag(conn, org_id: str, user_id: str, is_admin: bool) -> dict:
    """Grant/revoke the scoped Admin role. Owners are never also marked Admin."""
    row = get_org_membership(conn, org_id, user_id)
    if row is None:
        return {"updated": False, "error": "That person isn't a member of this org."}
    if row["is_owner"]:
        return {"updated": False, "error": "Owners already have full administrative access."}
    result = conn.execute(
        "UPDATE user_orgs SET is_admin = %s WHERE org_id = %s AND user_id = %s",
        (is_admin, org_id, user_id),
    )
    if result.rowcount > 0:
        from pmo_agents.pilot_setup import account_access_changed
        account_access_changed(conn, org_id, user_id)
    return {"updated": result.rowcount > 0, "error": None if result.rowcount > 0 else "That person isn't a member of this org."}


def set_org_member_area_access(
    conn, org_id: str, user_id: str, can_access_portfolio: bool, can_access_projects: bool,
) -> dict:
    """The new per-member Portfolio/Projects toggles -- an Owner (or operator) always bypasses
    both regardless of what's stored here (checked directly in require_org_access), so there's no
    equivalent "can't restrict the only Owner" guard needed the way remove/demote have."""
    result = conn.execute(
        "UPDATE user_orgs SET can_access_portfolio = %s, can_access_projects = %s "
        "WHERE org_id = %s AND user_id = %s",
        (can_access_portfolio, can_access_projects, org_id, user_id),
    )
    if result.rowcount == 0:
        return {"updated": False, "error": "That person isn't a member of this org."}
    return {"updated": True, "error": None}


def list_users(conn) -> list[dict]:
    rows = conn.execute("SELECT id, email, created_at FROM users ORDER BY email").fetchall()
    return [dict(r) for r in rows]


def grant_operator_access(conn, email: str) -> dict:
    """Mirrors grant_org_access's exact shape -- this app's only way to become an operator, since
    there's no self-service path (matches create_user/grant_org_access's own operator-CLI-only
    posture)."""
    user = get_user_by_email(conn, email)
    if user is None:
        raise ValueError(f"no user found with email {email!r}")
    conn.execute("UPDATE users SET is_operator = true WHERE id = %s", (user["id"],))
    return {"user_id": str(user["id"]), "email": email, "is_operator": True}


def badge_action_link(conn, org_id: str, badge_key: str) -> dict:
    """Where to send a user who wants to work toward a specific gamification badge (Ranking page).
    Ties to a REAL project already needing that kind of attention when one exists (e.g. a project
    with no budget set yet for "budget_boss"), falling back to a sensible prompt (start a new
    project, or a general dashboard) when nothing in the org currently qualifies -- never a dead
    link. `hint` explains WHY that destination was chosen, so this reads as a real recommendation,
    not just a generic nav link."""
    if badge_key == "first_contact":
        return {"url": f"/orgs/{org_id}/getting-started", "hint": "See what's suggested for you to do next."}

    if badge_key == "century_club":
        return {"url": f"/orgs/{org_id}/today", "hint": "Check what needs attention today -- any real action earns points."}

    if badge_key == "suggestion_slayer":
        row = conn.execute(
            "SELECT p.id, p.project_name FROM projects p WHERE p.org_id = %s AND ("
            "EXISTS (SELECT 1 FROM task_update_log t WHERE t.project_id = p.id AND t.status = 'pending') "
            "OR EXISTS (SELECT 1 FROM milestone_change_requests m WHERE m.project_id = p.id AND m.status = 'pending')"
            ") ORDER BY p.project_name LIMIT 1",
            (org_id,),
        ).fetchone()
        if row:
            return {"url": f"/orgs/{org_id}/projects/{row['id']}/task-updates",
                    "hint": f"{row['project_name']} has suggestions waiting for your review."}
        return {"url": f"/orgs/{org_id}/projects",
                "hint": "No suggestions are pending right now -- run a scan on a project to check for new ones."}

    if badge_key == "budget_boss":
        row = conn.execute(
            "SELECT id, project_name FROM projects WHERE org_id = %s AND status != 'draft' "
            "AND budget_amount IS NULL ORDER BY project_name LIMIT 1",
            (org_id,),
        ).fetchone()
        if row:
            return {"url": f"/orgs/{org_id}/projects/{row['id']}/resources",
                    "hint": f"{row['project_name']} has no budget set yet."}
        return {"url": f"/orgs/{org_id}/intake/new",
                "hint": "Every current project already has a budget -- start a new one to keep earning this badge."}

    if badge_key == "issue_terminator":
        row = conn.execute(
            "SELECT p.id, p.project_name FROM projects p WHERE p.org_id = %s "
            "AND EXISTS (SELECT 1 FROM issue_log i WHERE i.project_id = p.id AND i.status = 'open') "
            "ORDER BY p.project_name LIMIT 1",
            (org_id,),
        ).fetchone()
        if row:
            return {"url": f"/orgs/{org_id}/projects/{row['id']}",
                    "hint": f"{row['project_name']} has open issues to resolve."}
        return {"url": f"/orgs/{org_id}/projects",
                "hint": "No open issues right now -- run a scan on a project to check for new ones."}

    if badge_key == "closer":
        row = conn.execute(
            "SELECT id, project_name FROM projects WHERE org_id = %s AND status = 'finalized' "
            "ORDER BY project_name LIMIT 1",
            (org_id,),
        ).fetchone()
        if row:
            return {"url": f"/orgs/{org_id}/projects/{row['id']}",
                    "hint": f"{row['project_name']} may be ready to close once every deliverable is accepted."}
        return {"url": f"/orgs/{org_id}/intake/new",
                "hint": "Start and finish a project to earn this one."}

    if badge_key == "town_crier":
        row = conn.execute(
            "SELECT id, project_name FROM projects WHERE org_id = %s AND status = 'finalized' "
            "ORDER BY project_name LIMIT 1",
            (org_id,),
        ).fetchone()
        if row:
            return {"url": f"/orgs/{org_id}/projects/{row['id']}",
                    "hint": f"Generate an update for {row['project_name']}."}
        return {"url": f"/orgs/{org_id}/intake/new",
                "hint": "Start a project to begin generating updates."}

    return {"url": f"/orgs/{org_id}/projects", "hint": "View your projects."}
