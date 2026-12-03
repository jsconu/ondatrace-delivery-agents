"""Meant to run via the OS's own scheduler (same precedent as the calibration pipeline's weekly
source-discovery job and the digest agent -- no in-process scheduler anywhere in this codebase).
For every org past its `legacy_grace_period_ends_at` that STILL has no `stripe_customer_id`
(meaning nobody ever completed `/orgs/{org_id}/billing/setup`): revokes every currently-enabled
entitlement. A single, simple, fully-testable batch job -- no event-driven monitoring of a
Stripe-side subscription lifecycle that was deliberately never created for these orgs.

Usage:
    python scripts/enforce_legacy_billing_grace_period.py
"""

from __future__ import annotations

from pmo_agents.db import get_conn
from pmo_agents.maintenance import enforce_grace_period
from pmo_agents.observability import init_sentry


def main() -> None:
    with get_conn() as conn:
        results = enforce_grace_period(conn)
        conn.commit()

    for result in results:
        print(
            f"Revoked {result['revoked_count']} entitlement(s) for org {result['org_id']} "
            f"({result['name']}) -- grace period expired."
        )
    print(f"Done. {len(results)} org(s) processed.")


if __name__ == "__main__":
    init_sentry("script:enforce_legacy_billing_grace_period")
    main()
