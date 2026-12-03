"""Seeds local dev defaults: a dev org, an enabled 'intake' entitlement for it, and the global
default Intake question-tree config. Prints the org id to use with the CLI.
"""

from __future__ import annotations

import json
from pathlib import Path

from pmo_agents.agent_config import set_config
from pmo_agents.db import get_conn
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.observability import init_sentry

QUESTION_TREE_PATH = (
    Path(__file__).parent.parent / "src" / "pmo_agents" / "intake" / "question_tree_default.json"
)


def main() -> None:
    with get_conn() as conn:
        org_row = conn.execute(
            "INSERT INTO orgs (name) VALUES (%s) RETURNING id", ("Dev Org",)
        ).fetchone()
        org_id = str(org_row["id"])

        grant_entitlement(conn, org_id, "intake")

        question_tree = json.loads(QUESTION_TREE_PATH.read_text())
        set_config(conn, "intake", "question_tree", question_tree, org_id=None)

        # Orchestrator's routing/sequencing config -- global defaults an org can override later
        # with the same set_config mechanism, no code change needed.
        set_config(conn, "orchestrator", "conflict_resolution", {
            "override_severities": ["high", "critical"],
            "severity_floor": {"critical": "off_track", "high": "at_risk"},
        }, org_id=None)
        set_config(conn, "orchestrator", "freshness_thresholds", {
            "status_staleness_days": 14,
        }, org_id=None)
        set_config(conn, "orchestrator", "scheduled_cycle", {
            "comms_trigger_statuses": ["off_track", "at_risk"],
            "comms_escalation_statuses": ["off_track"],
            "comms_cadence_days_by_influence": {"high": 3, "medium": 7, "low": 14},
        }, org_id=None)

        # Budget/actuals tracking (Phase 37): the org-wide default hourly rate used to convert
        # logged time_entries hours into a labor cost -- no per-person rate exists anywhere in
        # this schema (person_name isn't a stable identity), so this single, org-overridable rate
        # is the real-sized scope. Reuses the same global-default-vs-org-override plumbing every
        # other tunable threshold in this codebase already uses.
        set_config(conn, "budget", "rate_thresholds", {
            "default_hourly_rate": 100,
        }, org_id=None)

        conn.commit()

    print(f"Seeded dev org: {org_id}")
    print(f"Run: python -m pmo_agents.intake.cli --org-id {org_id}")


if __name__ == "__main__":
    init_sentry("script:seed_defaults")
    main()
