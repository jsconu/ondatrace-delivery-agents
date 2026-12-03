"""Seeds agent_billing_plans from a local billing_plans.json (Phase 40) -- gitignored, since
Stripe Price IDs are environment-specific (test-mode vs. live-mode) and can't be hardcoded in
Python source. Copy billing_plans.json.example to billing_plans.json first and fill in REAL
Stripe Price IDs (create one Product + one recurring monthly Price per agent by hand in your own
Stripe Dashboard, test mode first) and real dollar prices -- a business decision for the user,
never invented here.

Usage:
    python scripts/seed_billing_plans.py
"""

from __future__ import annotations

import json
from pathlib import Path

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry

_PLANS_FILE = Path(__file__).parent / "billing_plans.json"

# The entitlement-gated, billable agents (confirmed via `grep -rn '@require_entitlement(' src/` at
# build time, Phase 40) -- orchestrator (no gate, ships free) and help_agent (no gate, product-
# usage support, not purchasable) are deliberately excluded. If a real new agent gets a gate later,
# add it here too; otherwise seeding a plan for an unknown/typo'd agent_name fails loudly below
# rather than silently letting a stale name into agent_billing_plans.
BILLABLE_AGENT_NAMES = {
    "intake", "backlog_ba", "status", "risk", "comms", "portfolio",
    "retrospective", "digest", "task_updates", "project_signals",
}


def main() -> None:
    if not _PLANS_FILE.exists():
        raise SystemExit(
            f"{_PLANS_FILE} not found -- copy billing_plans.json.example to billing_plans.json "
            "and fill in real Stripe Price IDs first."
        )

    data = json.loads(_PLANS_FILE.read_text())
    unknown = {plan["agent_name"] for plan in data["plans"]} - BILLABLE_AGENT_NAMES
    if unknown:
        raise SystemExit(
            f"billing_plans.json names agent(s) that aren't in the known entitlement-gated set: "
            f"{sorted(unknown)}. Expected a subset of {sorted(BILLABLE_AGENT_NAMES)} -- fix the "
            "file, or update BILLABLE_AGENT_NAMES above if a new agent was genuinely added."
        )

    with get_conn() as conn:
        for plan in data["plans"]:
            conn.execute(
                "INSERT INTO agent_billing_plans (agent_name, stripe_price_id, display_name, monthly_price_cents, description) "
                "VALUES (%(agent_name)s, %(stripe_price_id)s, %(display_name)s, %(monthly_price_cents)s, %(description)s) "
                "ON CONFLICT (agent_name) DO UPDATE SET "
                "stripe_price_id = EXCLUDED.stripe_price_id, display_name = EXCLUDED.display_name, "
                "monthly_price_cents = EXCLUDED.monthly_price_cents, description = EXCLUDED.description",
                {**plan, "description": plan.get("description")},
            )
        conn.commit()

    print(f"Seeded {len(data['plans'])} agent billing plan(s).")


if __name__ == "__main__":
    init_sentry("script:seed_billing_plans")
    main()
