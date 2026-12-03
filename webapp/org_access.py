"""What an authenticated user gets shown once inside a specific org -- distinct from webapp/auth.py
(who is this user, are they logged in, do they have terms accepted and org membership). Split out
of require_org_access itself (an architecture-review deepening, 2026-09-15): that function stays
the single seam every /orgs/{org_id}/... route depends on, but the billing gate and header-context
computation live here as plain, directly callable functions -- no Depends(), no Request object
where a narrower parameter will do -- so each is testable with a one-line call instead of a full
HTTP round trip through TestClient.

Both functions return their result rather than touching request.state themselves (require_org_access
does the actual stashing) -- neither needs a real Request/response object to be tested, just plain
arguments and a return value or a raised exception.
"""

from __future__ import annotations

from datetime import datetime, timezone

from pmo_agents.plan import plan_for
from pmo_agents.config import settings
from webapp.header_skyline import compute_header_skyline
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_agent.tools import fetch_latest_status_batch

# The header skyline is capped at this many buildings regardless of how many finalized projects
# the org actually has -- an org past this count still gets a real, cheap query (a plain LIMIT),
# just with the overflow surfaced as a count rather than an ever-shrinking wall of buildings.
_HEADER_SKYLINE_MAX_PROJECTS = 20


class BillingRequiredError(Exception):
    """Raised by check_billing_gate when an org has no Stripe customer on file, isn't
    billing_exempt, and is past any legacy grace period. Caught by an app-level exception handler
    (webapp/main.py) that redirects to that org's billing/setup page -- same
    redirect-from-deep-in-dependency-resolution pattern as NotAuthenticatedError/
    TermsNotAcceptedError (webapp/auth.py), carrying org_id since the redirect target is
    org-scoped."""

    def __init__(self, org_id: str, destination: str | None = None):
        self.org_id = org_id
        self.destination = destination or f"/orgs/{org_id}/billing/setup?blocked=1"
        super().__init__(f"org {org_id} has no billing set up")


def lite_setup_destination(conn, org_id: str) -> str | None:
    """Resume existing public Lite signups, without converting pilots or paid workspaces."""
    from pmo_agents.billing.lite_policy import AccountPlan
    from pmo_agents.billing.lite_store import account_plan

    plan = account_plan(conn, org_id)
    if plan == AccountPlan.LITE:
        return f"/orgs/{org_id}/welcome"
    if plan is not None or not settings.signup_lite_enabled:
        return None
    # Public Lite signup writes an org-specific $0 budget before email verification.
    # Do not use the effective budget, which can inherit a global default.
    row = conn.execute(
        "SELECT 1 FROM orgs o JOIN agent_config c ON c.org_id = o.id "
        "WHERE o.id = %s AND NOT o.is_pilot AND NOT o.billing_exempt "
        "AND o.stripe_customer_id IS NULL AND o.stripe_subscription_id IS NULL "
        "AND o.legacy_grace_period_ends_at IS NULL "
        "AND c.agent_name = 'worker' AND c.config_key = 'limits' "
        "AND c.config_value->'monthly_budget_usd' = '0'::jsonb",
        (org_id,),
    ).fetchone()
    return f"/orgs/{org_id}/lite/start" if row else None


def check_billing_gate(conn, org_id: str, path: str, is_operator: bool) -> dict | None:
    """Real enforcement, not just a passive banner: an org with no Stripe customer on file, not
    billing_exempt, and past any legacy grace period (or never had one -- true for every
    brand-new signup, since Phase 40's billing flow only ever grants entitlements via a real
    Checkout completion) should be blocked from the page it asked for. The billing/* path itself
    is exempted so there's always a way to actually fix this -- confirmed necessary via
    billing.py: choose-agents/setup/checkout-success/manage-agents all depend on
    require_org_access (via require_org_owner) too, so without this exemption the fix page would
    redirect to itself in a loop. A site-wide operator always bypasses this, same as every other
    org-level gate in require_org_access -- support access to a blocked customer's org shouldn't
    itself be blocked.

    Returns a billing_warning dict ({"org_id", "grace_period_ends_at"}) when the org is in an
    active legacy grace period (informational -- the caller surfaces this as a banner, never
    blocks); returns None when the org is fully clear OR the exemption applies; raises
    BillingRequiredError when genuinely blocked. Takes `path` (a plain string) rather than a
    Request object, and `is_operator` (a plain bool) rather than the whole user dict -- the
    narrowest inputs this check actually needs, so a test can call it with a literal string and
    bool instead of constructing a fake Request."""
    org = conn.execute(
        "SELECT stripe_customer_id, legacy_grace_period_ends_at, billing_exempt FROM orgs WHERE id = %s",
        (org_id,),
    ).fetchone()
    if org is None or org["stripe_customer_id"] is not None or org["billing_exempt"]:
        return None
    # Only explicitly activated Lite organizations bypass paid checkout.
    # A pending free signup has no plan row and remains gated.
    from pmo_agents.billing.lite_store import account_plan
    from pmo_agents.billing.lite_policy import AccountPlan
    if plan_for(conn, org_id).is_free:
        return None
    # A design partner has Team for a fixed term with no card (pmo_agents/billing/design_partner.py).
    from pmo_agents.billing import design_partner
    if design_partner.is_active(conn, org_id):
        return None

    grace_ends_at = org["legacy_grace_period_ends_at"]
    if grace_ends_at is not None and grace_ends_at > datetime.now(timezone.utc):
        return {"org_id": org_id, "grace_period_ends_at": grace_ends_at}

    if (is_operator or path.startswith(f"/orgs/{org_id}/billing/")
            or path == f"/orgs/{org_id}/lite/start"):
        return None

    raise BillingRequiredError(org_id, lite_setup_destination(conn, org_id))


def compute_header_context(conn, org_id: str, can_access_projects: bool) -> dict:
    """The Header Skyline: a real building per finalized project in the org, colored by that
    project's own latest Status Agent classification, distinct from the points-driven mascot/garden
    visualization (which reflects the viewing user's own progress, not project data). Two cheap, already-batched reads (a capped project list, a single
    status_reports batch query -- fetch_latest_status_batch is already used elsewhere in this app,
    e.g. the Projects list page) plus a total count for the "+N more" overflow case, then
    compute_header_skyline (webapp/header_skyline.py) does the actual layout math so the template
    only has to loop, never compute pixel positions itself.

    `can_access_projects` must be the SAME effective boolean (owner-or-operator-or-toggle) the
    caller already used to enforce the /projects area toggle -- this function never re-derives
    visibility itself. That single source of truth is the actual fix for a real, shipped bug: the
    toggle check and this computation used to be two separately-typed copies of the same
    condition, and a Member with Projects access explicitly disabled could still see every
    project's real name and status in the header on pages they were otherwise correctly blocked
    from. Returns {"header_skyline", "header_skyline_overflow"} -- None/0 when the caller can't
    see Projects at all, never touching request.state itself."""
    if not can_access_projects:
        return {"header_skyline": None, "header_skyline_overflow": 0}

    header_total_row = conn.execute(
        "SELECT count(*) AS n FROM projects WHERE org_id = %s AND status = 'finalized'", (org_id,)
    ).fetchone()
    header_project_rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND status = 'finalized' "
        "ORDER BY project_name LIMIT %s",
        (org_id, _HEADER_SKYLINE_MAX_PROJECTS),
    ).fetchall()
    header_project_ids = [str(r["id"]) for r in header_project_rows]
    header_status_batch = fetch_latest_status_batch(conn, header_project_ids)
    header_projects = [
        {
            "id": str(r["id"]),
            "name": r["project_name"],
            "status": (header_status_batch.get(str(r["id"])) or {}).get("overall_status"),
        }
        for r in header_project_rows
    ]
    return {
        "header_skyline": compute_header_skyline(header_projects),
        "header_skyline_overflow": max(0, header_total_row["n"] - len(header_project_rows)),
    }


def attention_view(request, conn, org_id: str, user: dict) -> AttentionView:
    """The Attention View for the signed-in member, limited to the projects require_org_access
    resolved for them (request.state.today_scope, which includes the Owner and operator override).
    Every web read of Today items, counts and item actions goes through this."""
    scope = request.state.today_scope
    return AttentionView(conn, org_id, str(user["id"]), only_projects=scope["project_ids"] if scope["restricted"] else None)
