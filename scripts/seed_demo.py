"""Seed the focused Ondatrace design-partner demo.

The scenario is intentionally small:
- Platform API has a real delivery problem.
- Customer Launch depends on that API.
- Training & Enablement depends on the launch and shares a constrained lead.
- two sources disagree on the launch date.
- one prior management decision is waiting for an outcome check.

The demo exists to prove: signal -> cross-project impact -> attention -> decision -> outcome.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

# Run as `python scripts/seed_demo.py`, which puts scripts/ -- not the repository root -- first on
# the import path, and webapp/ is not part of the installed package. Add the root explicitly so
# project modules resolve the same way they do under pytest (the same fix as
# scripts/railway_predeploy.py).
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pmo_agents.db import get_conn
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.observability import init_sentry
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.portfolio_intelligence.decision_outcomes import start_outcome_tracking
from pmo_agents.resources.tools import create_allocation
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.schedule.tools import create_dependency, create_milestone, create_task
from pmo_agents.state_change_proposals import create_state_change_proposal
from pmo_agents.status_agent.agent import run_status_check
from pmo_agents.workspace_discovery import refresh_workspace_discovery
from tests.fixtures.personas import FakeLLMClient, text_result
from webapp import queries
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

DEMO_ORG_NAME = "Ondatrace Design Partner Demo"
DEMO_EMAIL = "demo@ondatrace.local"
DEMO_PASSWORD = "demo12345"
TODAY = date.today()

ENTITLED_AGENTS = [
    "intake", "backlog_ba", "status", "risk", "comms", "portfolio",
    "project_signals", "retrospective", "task_updates", "digest",
]


def _no_op_llm() -> FakeLLMClient:
    return FakeLLMClient([text_result("Reviewed. Nothing further to add.")])


def reset_demo_org(conn) -> None:
    conn.execute("DELETE FROM orgs WHERE name = %s", (DEMO_ORG_NAME,))
    conn.execute("DELETE FROM users WHERE lower(email) = lower(%s)", (DEMO_EMAIL,))


def make_org(conn) -> str:
    row = conn.execute(
        "INSERT INTO orgs (name) VALUES (%s) RETURNING id", (DEMO_ORG_NAME,)
    ).fetchone()
    org_id = str(row["id"])
    for agent_name in ENTITLED_AGENTS:
        grant_entitlement(conn, org_id, agent_name)
    return org_id


def make_demo_user(conn, org_id: str) -> None:
    queries.create_user(conn, DEMO_EMAIL, hash_password(DEMO_PASSWORD), [org_id])
    user = queries.get_user_by_email(conn, DEMO_EMAIL)
    conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (user["id"], TERMS_VERSION),
    )


def make_project(conn, org_id: str, name: str, sponsor: str) -> str:
    row = conn.execute(
        """
        INSERT INTO projects (
          org_id, project_name, status, operating_mode, sponsor, problem_statement, objectives
        )
        VALUES (%s, %s, 'finalized', 'coaching', %s, %s, %s)
        RETURNING id
        """,
        (
            org_id,
            name,
            sponsor,
            f"Coordinate {name} with related delivery commitments.",
            '["Protect the customer commitment", "Surface material changes early"]',
        ),
    ).fetchone()
    return str(row["id"])


def add_relationship(conn, org_id: str, source: str, target: str, kind: str, description: str) -> None:
    conn.execute(
        """
        INSERT INTO project_relationships (
          org_id, source_project_id, target_project_id, relationship_type, description, confidence
        )
        VALUES (%s, %s, %s, %s, %s, 1.0)
        """,
        (org_id, source, target, kind, description),
    )


def seed_scenario(conn, org_id: str) -> dict:
    platform = make_project(conn, org_id, "Platform API", "VP Engineering")
    launch = make_project(conn, org_id, "Customer Launch", "VP Product")
    training = make_project(conn, org_id, "Training & Enablement", "VP Customer Success")

    # Platform API: the source delivery problem.
    create_milestone(
        conn, platform, "Production API ready",
        target_date=TODAY + timedelta(days=4), owner="Alex Chen",
    )
    auth_task = create_task(
        conn,
        platform,
        "Complete authentication endpoint",
        status="blocked",
        # At least 7 days overdue with work waiting on it: the risk rules rate that medium, the level
        # at which a problem is carried across to linked projects (cross_project.py).
        due_date=TODAY - timedelta(days=8),
    )
    regression_task = create_task(
        conn,
        platform,
        "Regression test API",
        status="in_progress",
        due_date=TODAY + timedelta(days=3),
    )
    create_dependency(conn, org_id, regression_task, auth_task)

    # Customer Launch: individually plausible, but exposed by the Platform dependency.
    create_milestone(
        conn, launch, "Customer go-live",
        target_date=TODAY + timedelta(days=14), owner="Maya Patel",
    )
    create_task(
        conn,
        launch,
        "Integration regression testing",
        status="in_progress",
        due_date=TODAY + timedelta(days=8),
    )

    # Training: looks healthy alone, but its content freeze follows the launch plan.
    create_milestone(
        conn, training, "Training content freeze",
        target_date=TODAY + timedelta(days=10), owner="Jordan Lee",
    )
    create_task(
        conn,
        training,
        "Finalize launch-date training materials",
        status="in_progress",
        due_date=TODAY + timedelta(days=9),
    )

    add_relationship(
        conn, org_id, platform, launch, "dependency",
        "Customer Launch regression testing waits on the production API.",
    )
    add_relationship(
        conn, org_id, launch, training, "shared_commitment",
        "Training materials and sessions are committed against the customer launch date.",
    )

    # Shared person makes the recovery window a portfolio-level tradeoff.
    create_allocation(conn, platform, "Alex Chen", 70, TODAY - timedelta(days=7))
    create_allocation(conn, launch, "Alex Chen", 45, TODAY - timedelta(days=7))

    # Real deterministic status/risk generation.
    for project_id in (platform, launch, training):
        run_status_check(conn, org_id, project_id, llm_client=_no_op_llm())
        run_risk_scan(conn, org_id, project_id, llm_client=_no_op_llm())

    # Conflicting working dates from two different sources. Ondatrace should surface disagreement,
    # not pick the newest value and pretend certainty.
    email_id = queries.insert_inbox_message(
        conn,
        org_id,
        "outlook_email",
        "vp-product@example.com",
        f"Customer Launch should move to {(TODAY + timedelta(days=21)).isoformat()} to protect testing.",
    )
    meeting_id = queries.insert_inbox_message(
        conn,
        org_id,
        "meeting_transcript",
        "Launch readiness meeting",
        f"The team is still planning around {(TODAY + timedelta(days=14)).isoformat()} for go-live.",
    )
    create_state_change_proposal(
        conn,
        org_id=org_id,
        project_id=launch,
        inbox_message_id=email_id,
        target_type="project",
        target_id=launch,
        field_name="target_completion_date",
        proposed_value=(TODAY + timedelta(days=21)).isoformat(),
        rationale="The executive sponsor proposed moving launch to protect regression testing.",
        evidence_refs=[{"source": "outlook_email", "message_id": email_id}],
        confidence=0.9,
        impact_time={"critical": True, "days": 7},
    )
    create_state_change_proposal(
        conn,
        org_id=org_id,
        project_id=launch,
        inbox_message_id=meeting_id,
        target_type="project",
        target_id=launch,
        field_name="target_completion_date",
        proposed_value=(TODAY + timedelta(days=14)).isoformat(),
        rationale="The readiness meeting continued to plan against the original go-live date.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": meeting_id}],
        confidence=0.8,
        impact_time={"critical": True, "days": 0},
    )

    # Prior management decision with an outcome still to verify.
    decision = conn.execute(
        """
        INSERT INTO decision_records (
          org_id, project_id, decision_text, rationale, actor, actor_role,
          decided_at, status, evidence_refs
        )
        VALUES (
          %s, %s,
          'Protect a five-day regression window before customer go-live',
          'Earlier integration defects escaped when the test window was compressed.',
          'VP Product', 'executive sponsor', now(), 'active', %s::jsonb
        )
        RETURNING id
        """,
        (
            org_id,
            launch,
            '[{"source":"prior_launch_review"}]',
        ),
    ).fetchone()
    decision_id = str(decision["id"])
    start_outcome_tracking(
        conn,
        decision_id,
        {
            "goal": "Preserve at least five full days of regression testing",
            "success_signal": "testing window >= 5 days before go-live",
        },
    )

    # Source-first discovery example: the work exists in the organization before it exists in
    # Ondatrace. Two systems use different names; discovery should group them and carry the evidence
    # forward rather than asking the user to recreate the initiative from scratch.
    discovery_email = conn.execute(
        """
        INSERT INTO inbox_messages (
          org_id, source, author, actor_role, body, status, source_reliability
        )
        VALUES (
          %s, 'outlook_email', 'vp-success@example.com', 'executive sponsor',
          %s, 'reviewed', 0.85
        )
        RETURNING id
        """,
        (
            org_id,
            f"Partner onboarding modernization should launch by {(TODAY + timedelta(days=45)).isoformat()}. "
            "We need Support, Implementation, and Product aligned before the first pilot.",
        ),
    ).fetchone()["id"]
    discovery_meeting = conn.execute(
        """
        INSERT INTO inbox_messages (
          org_id, source, author, body, status, source_reliability
        )
        VALUES (
          %s, 'meeting_transcript', 'Partner Ops review',
          %s, 'reviewed', 0.65
        )
        RETURNING id
        """,
        (
            org_id,
            "The Partner Launch workstream still needs implementation playbooks, support routing, "
            "and pilot readiness before go-live.",
        ),
    ).fetchone()["id"]
    conn.execute(
        """
        INSERT INTO project_suggestions (
          org_id, inbox_message_id, suggested_name, rationale, status
        )
        VALUES
          (%s, %s, 'Partner Onboarding Modernization',
           'The sponsor describes coordinated cross-functional rollout work.', 'open'),
          (%s, %s, 'Partner Launch',
           'The meeting describes the same rollout across implementation, support, and pilot readiness.', 'open')
        """,
        (org_id, discovery_email, org_id, discovery_meeting),
    )
    refresh_workspace_discovery(conn, org_id)

    # Build the actual Attention Queue producers.
    refresh_cross_project_findings(conn, org_id)
    detect_proposal_contradictions(conn, org_id)
    promote_open_contradictions_to_attention(conn, org_id)
    run_portfolio_rollup(conn, org_id, llm_client=_no_op_llm())

    return {
        "platform": platform,
        "launch": launch,
        "training": training,
        "decision": decision_id,
    }


def main() -> None:
    with get_conn() as conn:
        reset_demo_org(conn)
        org_id = make_org(conn)
        make_demo_user(conn, org_id)
        ids = seed_scenario(conn, org_id)
        conn.commit()

    print(f"Demo org id: {org_id}")
    print(f"Login: {DEMO_EMAIL} / {DEMO_PASSWORD}")
    print(f"Platform API: {ids['platform']}")
    print(f"Customer Launch: {ids['launch']}")
    print(f"Training & Enablement: {ids['training']}")
    print("Start: uvicorn webapp.main:app --reload --port 8000")
    print("Open: http://localhost:8000/login -> Today")


if __name__ == "__main__":
    init_sentry("script:seed_demo")
    main()
