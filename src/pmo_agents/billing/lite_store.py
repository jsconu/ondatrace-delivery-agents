"""Persisted Lite state and serialized quota preflight for future write routes.

Do NOT activate on signup yet. Only explicitly provisioned orgs have a plan row.
The transaction that invokes a preflight MUST also perform the matching write
before commit so the org-row lock protects count-based quota checks.
"""
from __future__ import annotations

from pmo_agents.billing.lite_policy import (
    AccountPlan, DEFAULT_LITE_LIMITS, LiteCapability, PolicyDecision, evaluate_lite_action, limits_for,
)


def account_plan(conn, org_id: str) -> AccountPlan | None:
    row = conn.execute(
        "SELECT plan FROM org_account_plans WHERE org_id = %s", (org_id,)
    ).fetchone()
    return AccountPlan(row["plan"]) if row else None


def create_lite_plan(conn, org_id: str) -> bool:
    """Opt-in only: creates a Lite plan if org has never been billed or exempted.

    The caller must already have verified owner email and authorized creation.
    Race-proof only when the surrounding org/account transaction is committed.
    """
    row = conn.execute(
        "SELECT stripe_customer_id, stripe_subscription_id, billing_exempt "
        "FROM orgs WHERE id = %s FOR UPDATE", (org_id,)
    ).fetchone()
    if row is None or row["stripe_customer_id"] or row["stripe_subscription_id"] or row["billing_exempt"]:
        return False
    inserted = conn.execute(
        "INSERT INTO org_account_plans(org_id, plan) VALUES (%s, %s) "
        "ON CONFLICT (org_id) DO NOTHING RETURNING org_id",
        (org_id, AccountPlan.LITE.value),
    ).fetchone()
    if inserted is None:
        return False
    # Lite has no scheduled checks. New organizations default to automation on, so say so here
    # rather than rely on the zero AI budget alone.
    conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    # This marker commits with first activation. Retrying verification, or downgrading from paid,
    # never queues another signup. Email delivery happens in the worker after the transaction commits.
    from pmo_agents.agent_config import set_config
    set_config(conn, "operator_notifications", "lite_signup", {"pending": True}, org_id)
    return True


def check_lite_write(conn, org_id: str, capability: LiteCapability) -> PolicyDecision | None:
    """Lock org before reading plan + usage. None means non-Lite (no Lite policy).

    The caller must keep this transaction/row lock through the actual write.
    Cross-project/tenant authorization is ALWAYS a separate prerequisite.
    """
    org = conn.execute("SELECT id FROM orgs WHERE id = %s FOR UPDATE", (org_id,)).fetchone()
    if org is None:
        return PolicyDecision(False, "Organization not found")
    plan = account_plan(conn, org_id)
    if plan not in (AccountPlan.LITE, AccountPlan.SOLO):
        return None
    limits = limits_for(plan)
    if capability == LiteCapability.CREATE_PROJECT:
        row = conn.execute(
            "SELECT count(*) AS n FROM projects WHERE org_id = %s AND status <> 'closed'",
            (org_id,),
        ).fetchone()
        return evaluate_lite_action(capability, active_projects=int(row["n"]), limits=limits)
    if capability == LiteCapability.INVITE_MEMBER:
        from pmo_agents.billing.seats import seats_used
        return evaluate_lite_action(capability, members=seats_used(conn, org_id), limits=limits)
    if capability == LiteCapability.PRIVATE_EVIDENCE:
        row = conn.execute(
            "SELECT submission_count AS n FROM lite_evidence_monthly_usage "
            "WHERE org_id = %s AND month_start = date_trunc('month', now())::date",
            (org_id,),
        ).fetchone()
        return evaluate_lite_action(
            capability, private_evidence_this_month=int(row["n"]) if row else 0, limits=limits
        )
    return evaluate_lite_action(capability, limits=limits)
