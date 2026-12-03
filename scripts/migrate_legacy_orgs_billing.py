"""One-time migration for existing, operator-provisioned orgs onto self-service billing
(Phase 40). Deliberately touches NO Stripe API at all -- no Customer, no Subscription, no
incomplete-anything to monitor (a `payment_behavior="default_incomplete"` subscription was
considered and rejected: an unconfirmed one auto-voids to a terminal `incomplete_expired` state
after ~23 hours, which would need exactly the bespoke expiry-monitoring code this design avoids).

For every org with no `stripe_customer_id` yet and at least one enabled `org_entitlements` row:
leaves entitlements exactly as-is, and sets `legacy_grace_period_ends_at` (only if not already
set, so re-running this script is safe and never resets an already-running grace period). A
banner then links each such org to a real Checkout flow seeded from its currently-enabled agents
(`GET /orgs/{org_id}/billing/setup`) -- the same webhook-driven code path a brand-new signup uses.

Usage:
    python scripts/migrate_legacy_orgs_billing.py [--grace-period-days 30]
"""

from __future__ import annotations

import argparse

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def migrate_legacy_orgs(conn, grace_period_days: int = 30) -> list[dict]:
    """Core logic, extracted so tests can call it directly against pg_conn without shelling out
    to a real production DB connection. Returns the list of {"id", "name"} rows migrated."""
    rows = conn.execute(
        "SELECT DISTINCT o.id, o.name FROM orgs o "
        "JOIN org_entitlements oe ON oe.org_id = o.id AND oe.enabled = true "
        "WHERE o.stripe_customer_id IS NULL AND o.legacy_grace_period_ends_at IS NULL"
    ).fetchall()

    for row in rows:
        conn.execute(
            "UPDATE orgs SET legacy_grace_period_ends_at = now() + (%s || ' days')::interval "
            "WHERE id = %s",
            (grace_period_days, row["id"]),
        )

    return [dict(r) for r in rows]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--grace-period-days", type=int, default=30)
    args = parser.parse_args()

    with get_conn() as conn:
        migrated = migrate_legacy_orgs(conn, args.grace_period_days)
        conn.commit()

    for row in migrated:
        print(f"Migrated org {row['id']} ({row['name']}) -- grace period set.")
    print(f"Done. {len(migrated)} org(s) started their {args.grace_period_days}-day billing grace period.")


if __name__ == "__main__":
    init_sentry("script:migrate_legacy_orgs_billing")
    main()
