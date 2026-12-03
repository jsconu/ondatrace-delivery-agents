"""Replay the design-partner demo one stage at a time.

seed_demo.py builds the finished picture in one go. This script tells the same story as five steps,
so a viewer can see what each new piece of evidence changes on Today:

1. baseline        three linked projects, all on track
2. delay           the Platform API authentication work blocks and goes overdue
3. conflict        an email and a meeting propose different new Customer Launch dates
4. decision        the sponsor accepts the later date, resolves the conflict and protects testing
5. follow-up       later evidence shows the regression window held; the outcome is recorded

Each stage runs the same producers the worker runs, prints what changed in the demo user's
attention queue (read through the MCP what_needs_attention tool, so it is exactly what an assistant
would see), and checks the result it should produce.

    python scripts/demo_walkthrough.py            run every stage, then sign in and open Today
    python scripts/demo_walkthrough.py --pause    stop after each stage so you can show Today
    python scripts/demo_walkthrough.py --check    exit 1 if any stage's check fails

It uses the offline stand-in model, so it costs nothing and gives the same result every run. One
honest limit: stage 3 supplies the proposed date changes along with the two messages, as
seed_demo.py does. In the product the AI reader writes those proposals from the messages; the
contradiction detection, review and resolution after that are the real code paths.

Dates are relative to today, so overdue work is overdue whenever you run it.
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from seed_demo import (  # noqa: E402
    DEMO_EMAIL,
    DEMO_ORG_NAME,
    DEMO_PASSWORD,
    TODAY,
    _no_op_llm,
    add_relationship,
    make_demo_user,
    make_org,
    make_project,
    reset_demo_org,
)

from pmo_agents import mcp_server  # noqa: E402
from pmo_agents.db import get_conn  # noqa: E402
from pmo_agents.decisions import create_decision  # noqa: E402
from pmo_agents.observability import init_sentry  # noqa: E402
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup  # noqa: E402
from pmo_agents.portfolio_intelligence.claims import record_conflict_review  # noqa: E402
from pmo_agents.portfolio_intelligence.contradictions import (  # noqa: E402
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings  # noqa: E402
from pmo_agents.portfolio_intelligence.decision_outcomes import (  # noqa: E402
    record_outcome,
    start_outcome_tracking,
)
from pmo_agents.resources.tools import create_allocation  # noqa: E402
from pmo_agents.risk_agent.agent import run_risk_scan  # noqa: E402
from pmo_agents.schedule.tools import create_dependency, create_milestone, create_task  # noqa: E402
from pmo_agents.state_change_execution import accept_state_change_proposal  # noqa: E402
from pmo_agents.state_change_proposals import (  # noqa: E402
    create_state_change_proposal,
    review_state_change_proposal,
)
from pmo_agents.status_agent.agent import run_status_check  # noqa: E402
from webapp import queries  # noqa: E402

ORIGINAL_GO_LIVE = TODAY + timedelta(days=14)
PROPOSED_GO_LIVE = TODAY + timedelta(days=21)
MEETING_GO_LIVE = TODAY + timedelta(days=17)
CROSS_PROJECT = "Platform API may affect Customer Launch"


def _refresh(conn, ctx: dict, project_keys) -> None:
    """What the worker does after new evidence: re-check the touched projects, then the portfolio."""
    for key in project_keys:
        run_status_check(conn, ctx["org_id"], ctx[key], llm_client=_no_op_llm())
        run_risk_scan(conn, ctx["org_id"], ctx[key], llm_client=_no_op_llm())
    refresh_cross_project_findings(conn, ctx["org_id"])
    detect_proposal_contradictions(conn, ctx["org_id"])
    promote_open_contradictions_to_attention(conn, ctx["org_id"])
    run_portfolio_rollup(conn, ctx["org_id"], llm_client=_no_op_llm())


def snapshot(conn, ctx: dict) -> dict:
    queue = mcp_server.what_needs_attention(conn, ctx["org_id"], ctx["user_id"], limit=20)["items"]
    contradictions = conn.execute(
        "SELECT status FROM contradiction_records WHERE org_id = %s", (ctx["org_id"],),
    ).fetchall()
    launch = conn.execute(
        "SELECT target_completion_date FROM projects WHERE id = %s", (ctx["launch"],),
    ).fetchone()
    decision = None
    if ctx.get("decision"):
        decision = conn.execute(
            "SELECT outcome_status FROM decision_records WHERE id = %s", (ctx["decision"],),
        ).fetchone()["outcome_status"]
    impact = conn.execute(
        "SELECT currently_supported FROM portfolio_findings WHERE org_id = %s AND status = 'open' "
        "AND finding_type = 'cross_project_impact' AND headline = %s", (ctx["org_id"], CROSS_PROJECT),
    ).fetchone()
    return {
        "attention": [item["headline"] for item in queue],
        "impact_supported": None if impact is None else impact["currently_supported"],
        "attention_kinds": {item["headline"]: item["kind"] for item in queue},
        "open_contradictions": sum(1 for r in contradictions if r["status"] == "open"),
        "resolved_contradictions": sum(1 for r in contradictions if r["status"] == "resolved"),
        "launch_date": str(launch["target_completion_date"]),
        "decision_outcome": decision,
    }


def _shows(snap: dict, text: str) -> bool:
    return any(text.lower() in headline.lower() for headline in snap["attention"])


# ---------- the five stages ----------

def stage_baseline(conn, ctx: dict) -> list[str]:
    org_id = ctx["org_id"]
    ctx["platform"] = make_project(conn, org_id, "Platform API", "VP Engineering")
    ctx["launch"] = make_project(conn, org_id, "Customer Launch", "VP Product")
    ctx["training"] = make_project(conn, org_id, "Training & Enablement", "VP Customer Success")
    conn.execute(
        "UPDATE projects SET target_completion_date = %s WHERE id = %s", (ORIGINAL_GO_LIVE, ctx["launch"]),
    )

    create_milestone(conn, ctx["platform"], "Production API ready",
                     target_date=TODAY + timedelta(days=4), owner="Alex Chen")
    ctx["auth_task"] = create_task(conn, ctx["platform"], "Complete authentication endpoint",
                                   status="in_progress", due_date=TODAY + timedelta(days=2))
    regression = create_task(conn, ctx["platform"], "Regression test API",
                             status="not_started", due_date=TODAY + timedelta(days=3))
    create_dependency(conn, org_id, regression, ctx["auth_task"])
    create_milestone(conn, ctx["launch"], "Customer go-live", target_date=ORIGINAL_GO_LIVE, owner="Maya Patel")
    create_task(conn, ctx["launch"], "Integration regression testing",
                status="in_progress", due_date=TODAY + timedelta(days=8))
    create_milestone(conn, ctx["training"], "Training content freeze",
                     target_date=TODAY + timedelta(days=10), owner="Jordan Lee")
    create_task(conn, ctx["training"], "Finalize launch-date training materials",
                status="in_progress", due_date=TODAY + timedelta(days=9))

    add_relationship(conn, org_id, ctx["platform"], ctx["launch"], "dependency",
                     "Customer Launch regression testing waits on the production API.")
    add_relationship(conn, org_id, ctx["launch"], ctx["training"], "shared_commitment",
                     "Training materials and sessions are committed against the customer launch date.")
    create_allocation(conn, ctx["platform"], "Alex Chen", 20, TODAY - timedelta(days=7))
    create_allocation(conn, ctx["launch"], "Alex Chen", 15, TODAY - timedelta(days=7))

    _refresh(conn, ctx, ("platform", "launch", "training"))
    return ["Created three linked projects with work on schedule; Alex Chen splits 35 hours a week across two."]


def stage_delay(conn, ctx: dict) -> list[str]:
    conn.execute(
        "UPDATE tasks SET status = 'blocked', due_date = %s WHERE id = %s",
        (TODAY - timedelta(days=8), ctx["auth_task"]),
    )
    conn.execute(
        "UPDATE resource_allocations SET hours_per_week = 30 WHERE project_id = %s AND person_name = 'Alex Chen'",
        (ctx["platform"],),
    )
    _refresh(conn, ctx, ("platform", "launch"))
    return [
        "Authentication endpoint is now blocked and eight days overdue, holding up API regression testing.",
        "Alex Chen was pulled onto Platform API to unblock it: 30 hours there plus 15 on Customer Launch.",
    ]


def stage_conflict(conn, ctx: dict) -> list[str]:
    org_id = ctx["org_id"]
    email_id = queries.insert_inbox_message(
        conn, org_id, "outlook_email", "vp-product@example.com",
        f"Customer Launch should move to {PROPOSED_GO_LIVE.isoformat()} to protect testing.",
    )
    meeting_id = queries.insert_inbox_message(
        conn, org_id, "meeting_transcript", "Launch readiness meeting",
        f"The team agreed to slip go-live a few days, to {MEETING_GO_LIVE.isoformat()}, and keep testing tight.",
    )
    # What the AI reader would propose from those two messages (see the module docstring).
    ctx["email_proposal"] = create_state_change_proposal(
        conn, org_id=org_id, project_id=ctx["launch"], inbox_message_id=email_id,
        target_type="project", target_id=ctx["launch"], field_name="target_completion_date",
        current_value=ORIGINAL_GO_LIVE.isoformat(), proposed_value=PROPOSED_GO_LIVE.isoformat(),
        rationale="The executive sponsor proposed moving launch to protect regression testing.",
        evidence_refs=[{"source": "outlook_email", "message_id": email_id}],
        confidence=0.9, impact_time={"critical": True, "days": 7},
    )
    ctx["meeting_proposal"] = create_state_change_proposal(
        conn, org_id=org_id, project_id=ctx["launch"], inbox_message_id=meeting_id,
        target_type="project", target_id=ctx["launch"], field_name="target_completion_date",
        current_value=ORIGINAL_GO_LIVE.isoformat(), proposed_value=MEETING_GO_LIVE.isoformat(),
        rationale="The readiness meeting agreed a shorter slip that compresses regression testing.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": meeting_id}],
        confidence=0.8, impact_time={"critical": True, "days": 3},
    )
    _refresh(conn, ctx, ())
    return [
        f"An email from the sponsor says go-live moves to {PROPOSED_GO_LIVE.isoformat()}.",
        f"The readiness meeting agreed a shorter slip, to {MEETING_GO_LIVE.isoformat()}.",
    ]


def stage_decision(conn, ctx: dict) -> list[str]:
    org_id = ctx["org_id"]
    reason = "Moving go-live keeps five full days of regression testing after the API fix."
    accept_state_change_proposal(
        conn, org_id, ctx["email_proposal"], reviewed_by="VP Product", review_reason=reason,
        accepted_by_user_id=ctx["user_id"],
    )
    review_state_change_proposal(
        conn, ctx["meeting_proposal"], status="rejected", reviewed_by="VP Product",
        review_reason="Three days would squeeze regression testing to two days.",
    )
    # Resolve the conflict the way Today's Resolve button does (update_attention_finding in
    # webapp/routes/attention_actions.py): record the review, then close the attention item.
    for finding in conn.execute(
        "SELECT id, evidence_refs FROM portfolio_findings WHERE org_id = %s "
        "AND finding_type = 'contradiction' AND status = 'open'", (org_id,),
    ).fetchall():
        for ref in finding["evidence_refs"] or []:
            if ref.get("contradiction_id"):
                record_conflict_review(conn, org_id=org_id, contradiction_id=ref["contradiction_id"],
                                       status="resolved", actor="VP Product", reason=reason)
        conn.execute(
            "UPDATE portfolio_findings SET status = 'resolved', reviewed_at = now(), reviewed_by = %s, "
            "resolved_at = now() WHERE id = %s AND org_id = %s",
            ("VP Product", finding["id"], org_id),
        )
    ctx["decision"] = create_decision(
        conn, org_id=org_id, project_id=ctx["launch"],
        decision_text="Protect a five-day regression window before customer go-live",
        rationale="Earlier integration defects escaped when the test window was compressed.",
        actor="VP Product", actor_role="executive sponsor",
        linked_change_proposal_ids=[ctx["email_proposal"]],
    )
    start_outcome_tracking(conn, ctx["decision"], {
        "goal": "Preserve at least five full days of regression testing",
        "success_signal": "testing window >= 5 days before go-live",
    })
    _refresh(conn, ctx, ("launch",))
    return [
        f"The sponsor accepted the {PROPOSED_GO_LIVE.isoformat()} date; the plan now says so.",
        "The meeting's shorter slip was rejected and the source conflict resolved, with the reason.",
        "Decision recorded: protect five days of regression testing. Its outcome is now being tracked.",
    ]


def stage_follow_up(conn, ctx: dict) -> list[str]:
    conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (ctx["auth_task"],))
    signal = mcp_server.add_signal(
        conn, ctx["org_id"], ctx["user_id"],
        "Launch readiness: the authentication endpoint shipped and integration regression testing "
        "ran six full days before go-live with no open defects.",
        source="meeting_transcript", author="Launch readiness meeting",
    )
    record_outcome(
        conn, ctx["decision"], outcome_status="achieved",
        summary="Regression testing ran six full days before go-live.",
        evidence=[{"source": "meeting_transcript", "message_id": signal["signal_id"]}],
    )
    _refresh(conn, ctx, ("platform", "launch"))
    return [
        "The authentication endpoint is done.",
        "A later meeting note (added through the MCP add_signal tool) says testing ran six days.",
        "The decision's outcome is recorded as achieved, citing that note.",
    ]


def _expect(checks: list, name: str, passed: bool) -> None:
    checks.append((name, bool(passed)))


def check_baseline(before, after, ctx):
    checks = []
    _expect(checks, "no cross-project impact while everything is on track", not _shows(after, CROSS_PROJECT))
    _expect(checks, "no source conflicts yet", after["open_contradictions"] == 0)
    return checks


def check_delay(before, after, ctx):
    checks = []
    _expect(checks, f'Today shows "{CROSS_PROJECT}"', _shows(after, CROSS_PROJECT))
    return checks


def check_conflict(before, after, ctx):
    checks = []
    _expect(checks, "one open conflict about the launch date", after["open_contradictions"] == 1)
    _expect(checks, "the conflict is on Today",
            any(kind == "contradiction" for kind in after["attention_kinds"].values()))
    _expect(checks, "the plan's date is unchanged until someone decides", after["launch_date"] == ORIGINAL_GO_LIVE.isoformat())
    return checks


def check_decision(before, after, ctx):
    checks = []
    _expect(checks, "the plan now shows the accepted date", after["launch_date"] == PROPOSED_GO_LIVE.isoformat())
    _expect(checks, "the conflict is resolved", after["open_contradictions"] == 0 and after["resolved_contradictions"] == 1)
    _expect(checks, "the conflict has left Today",
            not any(kind == "contradiction" for kind in after["attention_kinds"].values()))
    _expect(checks, "the decision's outcome is pending", after["decision_outcome"] == "pending")
    return checks


def check_follow_up(before, after, ctx):
    checks = []
    _expect(checks, "the decision's outcome is achieved", after["decision_outcome"] == "achieved")
    # Silence is never treated as resolution (ADR-0004): the impact stays for a person to close,
    # but it is marked as no longer supported by current evidence.
    _expect(checks, "the Platform API impact is marked no longer supported", after["impact_supported"] is False)
    return checks


# Annotated so tests/test_script_entry_points.py's imports-only check skips it (it names functions).
STAGES: list = [
    ("Baseline", stage_baseline, check_baseline),
    ("Delay", stage_delay, check_delay),
    ("Conflicting update", stage_conflict, check_conflict),
    ("Human decision", stage_decision, check_decision),
    ("Follow-up evidence", stage_follow_up, check_follow_up),
]


def run(conn, *, pause=None, out=print) -> list[tuple[str, str, bool]]:
    """Run every stage on the demo org. Returns (stage, check, passed) for every check."""
    reset_demo_org(conn)
    ctx = {"org_id": make_org(conn)}
    make_demo_user(conn, ctx["org_id"])
    ctx["user_id"] = str(queries.get_user_by_email(conn, DEMO_EMAIL)["id"])
    results = []
    before = {"attention": [], "attention_kinds": {}}
    for number, (title, stage, check) in enumerate(STAGES, start=1):
        done = stage(conn, ctx)
        after = snapshot(conn, ctx)
        out(f"\n{number}. {title}")
        for line in done:
            out(f"   - {line}")
        added = [h for h in after["attention"] if h not in before["attention"]]
        gone = [h for h in before["attention"] if h not in after["attention"]]
        for headline in added:
            out(f"   + Today: {headline}")
        for headline in gone:
            out(f"   - Today: {headline}")
        if not added and not gone:
            out("   = Today: no change")
        for name, passed in check(before, after, ctx):
            out(f"   [{'ok' if passed else 'FAILED'}] {name}")
            results.append((title, name, passed))
        before = after
        if pause is not None:
            conn.commit()
            pause(number, title)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pause", action="store_true", help="stop after each stage so you can show Today")
    parser.add_argument("--check", action="store_true", help="exit 1 if any stage's check fails")
    args = parser.parse_args(argv)
    # Headlines contain arrows and dashes a Windows console's default code page can't print.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    def pause(number, title):
        if number < len(STAGES):
            input(f"\n   Stage {number} saved. Show Today, then press Enter for stage {number + 1}... ")

    with get_conn() as conn:
        results = run(conn, pause=pause if args.pause else None)
        conn.commit()
        org_id = conn.execute("SELECT id FROM orgs WHERE name = %s", (DEMO_ORG_NAME,)).fetchone()["id"]

    failed = [r for r in results if not r[2]]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed.")
    print(f"Sign in as {DEMO_EMAIL} / {DEMO_PASSWORD} and open Today.")
    print(f"For an AI assistant: python -m pmo_agents.mcp_server --org-id {org_id} --user-email {DEMO_EMAIL}")
    return 1 if (args.check and failed) else 0


if __name__ == "__main__":
    init_sentry("script:demo_walkthrough")
    raise SystemExit(main())
