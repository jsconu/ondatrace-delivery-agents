"""Totals for the owner dashboard (/admin): how many people and accounts there are, and their status.

Counts only. Nothing here reads project content, evidence, findings or source text.

"Active" means the person had a signed-in session seen in the window (sessions.last_seen_at).

Account statuses come from what is stored: org_account_plans (Lite and Solo, checked first), orgs.stripe_subscription_id and
invoice_subscription_id (a subscription exists), is_pilot and billing_exempt. Whether a subscription is in trial,
past due or cancelled is known only to Stripe and is not stored, so it is not shown here.
"""

ACCOUNT_STATUSES = [
    ("design_partner", "Design partner (free Team term)"),
    ("lite", "Lite"),
    ("solo", "Solo"),
    ("subscribed", "Subscribed (Team, PMO or invoice)"),
    ("pilot", "Pilot"),
    ("billing_exempt", "Billing-exempt"),
    ("none", "No plan or subscription"),
]

_ACCOUNT_STATUS = """
    CASE WHEN o.is_pilot THEN 'pilot'
         WHEN o.billing_exempt THEN 'billing_exempt'
         WHEN o.design_partner_started_at IS NOT NULL AND o.design_partner_ended_at IS NULL THEN 'design_partner'
         -- The plan row is the current entitlement. A cancelled account keeps its old Stripe subscription
         -- ID for re-upgrade, so the ID alone must not outrank Lite.
         WHEN EXISTS (SELECT 1 FROM org_account_plans a WHERE a.org_id = o.id AND a.plan = 'free_individual') THEN 'lite'
         WHEN EXISTS (SELECT 1 FROM org_account_plans a WHERE a.org_id = o.id AND a.plan = 'solo') THEN 'solo'
         WHEN o.stripe_subscription_id IS NOT NULL OR o.invoice_subscription_id IS NOT NULL THEN 'subscribed'
         ELSE 'none' END
"""


def totals(conn) -> dict:
    people = conn.execute(
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE created_at > now() - interval '7 days') AS new_7,
               count(*) FILTER (WHERE email_verified_at IS NOT NULL) AS verified,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM sessions s WHERE s.user_id = u.id
                                              AND s.last_seen_at > now() - interval '7 days')) AS active_7,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM sessions s WHERE s.user_id = u.id
                                              AND s.last_seen_at > now() - interval '30 days')) AS active_30,
               count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM user_orgs m WHERE m.user_id = u.id)) AS no_team
        FROM users u
        """).fetchone()
    accounts = conn.execute(
        "SELECT count(*) AS total, count(*) FILTER (WHERE created_at > now() - interval '7 days') AS new_7 FROM orgs"
    ).fetchone()
    invites = conn.execute(
        "SELECT count(*) AS pending FROM org_member_invites WHERE accepted_at IS NULL AND expires_at > now()"
    ).fetchone()
    by_status = {r["status"]: r["n"] for r in conn.execute(
        f"SELECT {_ACCOUNT_STATUS} AS status, count(*) AS n FROM orgs o GROUP BY 1").fetchall()}
    return {
        "people": dict(people), "accounts": dict(accounts), "pending_invites": invites["pending"],
        "account_statuses": [{"key": k, "label": label, "count": by_status.get(k, 0)} for k, label in ACCOUNT_STATUSES],
    }
