"""Design partners: the Team plan, free, for a fixed term, given by an operator to an invited free account.

The offer (owner, 2026-11-16): invited accounts only, at most PLACES of them, Team for up to 5 people, no card,
TERM_DAYS long. In return the partner gives a short call each month and may be quoted with their approval; that
part is agreed by email (docs/design_partner_self_serve.md), not enforced here.

A term gives exactly what a Team subscription gives (plan row, seat tier, core agents, scheduled checks) and ends
the way a cancelled subscription ends: back to the free plan, nothing deleted, no project closed, nobody removed.
A partner who subscribes during the term simply becomes a paying account; the term is marked over and the
subscription decides everything from then on (webapp/routes/billing.py, _reconcile_entitlements).

Nothing here funds AI: reading and reasoning stay on each person's own Claude.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from pmo_agents.billing.lite_policy import AccountPlan
from pmo_agents.billing.lite_store import account_plan
from pmo_agents.billing.plans import CORE_AGENTS, TIERS_BY_KEY
from pmo_agents.entitlements import grant_entitlement, revoke_entitlement

PLACES = 10
TERM_DAYS = 90
REMINDER_DAYS = 7
REMINDER_AGENT = "design_partner"
REMINDER_KEY = "expiry_reminder_sent"
TIER = TIERS_BY_KEY["small"]  # Team: up to 5 people


class NotEligible(ValueError):
    """Raised with a sentence an operator can read."""


@dataclass(frozen=True)
class Term:
    started_at: datetime
    ends_at: datetime
    ended_at: datetime | None

    @property
    def active(self) -> bool:
        return self.ended_at is None


def term(conn, org_id) -> Term | None:
    """The account's term, running or over, or None when it never had one."""
    row = conn.execute(
        "SELECT design_partner_started_at AS s, design_partner_ends_at AS e, design_partner_ended_at AS x "
        "FROM orgs WHERE id = %s", (str(org_id),)).fetchone()
    return Term(row["s"], row["e"], row["x"]) if row and row["s"] else None


def is_active(conn, org_id) -> bool:
    current = term(conn, org_id)
    return current is not None and current.active


def places_taken(conn) -> int:
    """Every account that has ever started a term counts; a finished term does not free its place."""
    return conn.execute("SELECT count(*) AS n FROM orgs WHERE design_partner_started_at IS NOT NULL").fetchone()["n"]


def start(conn, org_id, *, now: datetime | None = None, days: int = TERM_DAYS) -> Term:
    """Start the term for a free account. Raises NotEligible when the account can't have one."""
    org_id = str(org_id)
    now = now or datetime.now(timezone.utc)
    # Places belong to the whole program. An organization lock alone permits two accounts to take the last place.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("design-partner-places",))
    org = conn.execute(
        "SELECT is_pilot, billing_exempt, design_partner_started_at FROM orgs WHERE id = %s FOR UPDATE",
        (org_id,)).fetchone()
    if org is None:
        raise NotEligible("That account does not exist.")
    if org["design_partner_started_at"] is not None:
        raise NotEligible("This account has already had its design-partner term.")
    if org["is_pilot"] or org["billing_exempt"]:
        raise NotEligible("Pilot and billing-exempt accounts already have full access.")
    plan = account_plan(conn, org_id)
    if plan != AccountPlan.LITE:
        why = {AccountPlan.SOLO: "This one pays for Solo.", AccountPlan.TEAM: "This one already has Team.",
               None: "This one has not finished setting up its free plan yet."}[plan]
        raise NotEligible(f"Only an account on the free plan can become a design partner. {why}")
    if places_taken(conn) >= PLACES:
        raise NotEligible(f"All {PLACES} design-partner places are taken.")
    ends_at = now + timedelta(days=days)
    conn.execute(
        "UPDATE orgs SET design_partner_started_at = %s, design_partner_ends_at = %s, design_partner_ended_at = NULL, "
        "plan_tier = %s, automation_enabled = true WHERE id = %s", (now, ends_at, TIER.key, org_id))
    conn.execute("UPDATE org_account_plans SET plan = %s, updated_at = now() WHERE org_id = %s",
                 (AccountPlan.TEAM.value, org_id))
    for agent in sorted(CORE_AGENTS):
        grant_entitlement(conn, org_id, agent)
    return Term(now, ends_at, None)


def end(conn, org_id, *, now: datetime | None = None) -> bool:
    """End a running term: back to the free plan. Keeps every project, person and note. False when none runs."""
    org_id = str(org_id)
    conn.execute("SELECT id FROM orgs WHERE id = %s FOR UPDATE", (org_id,))
    if not is_active(conn, org_id):
        return False
    from pmo_agents.worker.limits import set_limits
    conn.execute(
        "UPDATE orgs SET design_partner_ended_at = %s, plan_tier = NULL, automation_enabled = false WHERE id = %s",
        (now or datetime.now(timezone.utc), org_id))
    conn.execute("UPDATE org_account_plans SET plan = %s, updated_at = now() WHERE org_id = %s",
                 (AccountPlan.LITE.value, org_id))
    for agent in sorted(CORE_AGENTS):
        revoke_entitlement(conn, org_id, agent)
    set_limits(conn, org_id, llm_calls_per_24h=0, monthly_budget_usd=0)
    return True


def paid_plan_took_over(conn, org_id, *, now: datetime | None = None) -> None:
    """The partner subscribed during the term. Mark the term over and change nothing else."""
    conn.execute(
        "UPDATE orgs SET design_partner_ended_at = %s WHERE id = %s AND design_partner_started_at IS NOT NULL "
        "AND design_partner_ended_at IS NULL", (now or datetime.now(timezone.utc), str(org_id)))


def end_due(conn, *, now: datetime | None = None) -> int:
    """End every term whose end date has passed. Run by the worker."""
    now = now or datetime.now(timezone.utc)
    due = conn.execute(
        "SELECT id FROM orgs WHERE design_partner_started_at IS NOT NULL AND design_partner_ended_at IS NULL "
        "AND design_partner_ends_at <= %s", (now,)).fetchall()
    return sum(1 for r in due if end(conn, r["id"], now=now))


def reminder_orgs(conn, *, now: datetime | None = None) -> list[str]:
    """Running terms in their final week, excluding reminders already accepted for delivery."""
    now = now or datetime.now(timezone.utc)
    return [str(row["id"]) for row in conn.execute(
        "SELECT o.id FROM orgs o WHERE o.design_partner_started_at IS NOT NULL "
        "AND o.design_partner_ended_at IS NULL AND o.design_partner_ends_at > %s "
        "AND o.design_partner_ends_at <= %s AND NOT EXISTS ("
        "SELECT 1 FROM agent_config c WHERE c.org_id=o.id AND c.agent_name=%s AND c.config_key=%s) "
        "ORDER BY o.design_partner_ends_at, o.id",
        (now, now + timedelta(days=REMINDER_DAYS), REMINDER_AGENT, REMINDER_KEY)).fetchall()]


def send_expiry_reminder(conn, org_id, sender, *, base_url: str = "", now: datetime | None = None) -> bool:
    """Notify current verified owners once. The caller commits the delivery receipt with its job result."""
    from pmo_agents.agent_config import set_config

    org_id = str(org_id)
    now = now or datetime.now(timezone.utc)
    # Recheck after locking so an early end or paid conversion cannot leave an obsolete reminder queued.
    conn.execute("SELECT id FROM orgs WHERE id=%s FOR UPDATE", (org_id,))
    if org_id not in reminder_orgs(conn, now=now):
        return False
    owners = conn.execute(
        "SELECT DISTINCT u.email FROM users u JOIN user_orgs m ON m.user_id=u.id "
        "WHERE m.org_id=%s AND m.is_owner AND u.email_verified_at IS NOT NULL ORDER BY u.email",
        (org_id,)).fetchall()
    if not owners:
        raise RuntimeError("The design-partner reminder needs a verified account owner.")
    current = term(conn, org_id)
    end_date = current.ends_at.astimezone(timezone.utc).strftime("%B %d, %Y")
    body = (f"Your free Ondatrace Team design-partner term ends on {end_date} (UTC).\n\n"
            "Your account then returns to the free individual plan. Your saved projects and notes are kept. "
            "The free plan allows one person and one active project.\n\n"
            "You can review the term end date under Settings, Your plan.")
    if base_url:
        body += f"\n\nOpen your workspace: {base_url.rstrip('/')}/orgs/{org_id}/settings"
    if not sender.configured or sender.send([row["email"] for row in owners],
                                            "Your Ondatrace design-partner term ends soon", body) is False:
        raise RuntimeError("The design-partner reminder was not accepted for delivery.")
    set_config(conn, REMINDER_AGENT, REMINDER_KEY,
               {"sent_at": now.isoformat(), "ends_at": current.ends_at.isoformat()}, org_id)
    return True
