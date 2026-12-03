"""How many people a team can have, from the team-size tier it pays for.

Everyone with a sign-in on the team counts, owner included, and so does every invitation not yet
accepted or expired, so a full team can't send more invitations than it has room for. A team with
no tier (orgs.plan_tier NULL: billed by invoice, a pilot, or on the first flat prices) has no cap.

A team that ends up over its cap (it moved down a tier) keeps everyone; it just can't add anyone
until it's under the cap again or moves up.
"""

from __future__ import annotations

from pmo_agents.plan import plan_for
from pmo_agents import invitations

from dataclasses import dataclass

from pmo_agents.billing.plans import TIERS_BY_KEY, Tier, next_tier


class SeatLimitReached(ValueError):
    """Raised when adding one more person would put the team over its plan's cap."""


@dataclass(frozen=True)
class SeatStatus:
    tier: Tier
    used: int
    next_tier: Tier | None

    @property
    def full(self) -> bool:
        return self.used >= self.tier.seats


def _tier(conn, org_id: str, *, lock: bool = False) -> Tier | None:
    row = conn.execute(
        "SELECT plan_tier, billing_exempt FROM orgs WHERE id = %s" + (" FOR UPDATE" if lock else ""), (org_id,),
    ).fetchone()
    if row is None or row["billing_exempt"] or not row["plan_tier"]:
        return None
    return TIERS_BY_KEY.get(row["plan_tier"])


def seats_used(conn, org_id: str) -> int:
    row = conn.execute(
        "SELECT (SELECT count(*) FROM user_orgs WHERE org_id = %(o)s) + "
        "(SELECT count(*) FROM org_member_invites WHERE org_id = %(o)s AND " + invitations.open_sql() + ") AS n",
        {"o": org_id},
    ).fetchone()
    return int(row["n"])


def seat_status(conn, org_id: str) -> SeatStatus | None:
    """None when the team has no cap."""
    tier = _tier(conn, org_id)
    if tier is None:
        return None
    return SeatStatus(tier, seats_used(conn, org_id), next_tier(tier.key))


def _already_counted(conn, org_id: str, email: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %(o)s AND lower(u.email) = lower(%(e)s) "
        "UNION ALL SELECT 1 FROM org_member_invites WHERE org_id = %(o)s AND lower(email) = lower(%(e)s) "
        "AND " + invitations.open_sql() + " LIMIT 1",
        {"o": org_id, "e": email},
    ).fetchone() is not None


def check_room_for(conn, org_id: str, email: str) -> None:
    """Raise SeatLimitReached unless the team has room for one more person. Someone already on the
    team, or already invited, takes no new seat. Locks the team's row so two invitations sent at
    the same moment can't both take the last seat."""
    # Lite must enforce the one-person cap even though it has no paid
    # plan_tier. Hold the org lock until the invitation/member write commits.
    from pmo_agents.billing.lite_store import account_plan, check_lite_write
    from pmo_agents.billing.lite_policy import AccountPlan, LiteCapability
    # Lock before both the plan check and the already-invited lookup. Two
    # concurrent invitations must observe the same serialized seat state.
    conn.execute("SELECT id FROM orgs WHERE id=%s FOR UPDATE", (org_id,))
    if plan_for(conn, org_id).is_free:
        if _already_counted(conn, org_id, email):
            return
        decision = check_lite_write(conn, org_id, LiteCapability.INVITE_MEMBER)
        if decision is None or not decision.allowed:
            raise SeatLimitReached(decision.reason if decision else "Lite seat limit unavailable.")
        return
    tier = _tier(conn, org_id, lock=True)
    if tier is None or _already_counted(conn, org_id, email):
        return
    used = seats_used(conn, org_id)
    if used < tier.seats:
        return
    upgrade = next_tier(tier.key)
    people = "person" if tier.seats == 1 else "people"
    message = (f"Your {tier.name} plan covers {tier.seats} {people}, and your team has {used}, counting "
               f"invitations not yet accepted.")
    if upgrade:
        message += f" Move up to {upgrade.name} to add more, or remove someone first."
    else:
        message += " Talk to us about an enterprise plan to add more, or remove someone first."
    raise SeatLimitReached(message)
