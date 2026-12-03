"""Backend latency baseline for the assistant tools: how long do they take on a realistic organization?

Seeds one organization (12 projects, tasks, risks, links, proposals) inside a transaction that is ALWAYS rolled back, then
calls each tool through the real server path (identity, shared limits, audit) many times and prints p50/p95. It uses the
test database by default (TEST_DATABASE_URL), never production, makes no model call and leaves nothing behind.

This is the backend alone, on one machine with a local database. It does not include the network, Claude's own time to
read and answer, or a production database, so it says nothing about the plan's end-to-end targets; run the real-host drill
for those. Its use is to catch regressions and to see what the governance layer (audit, limits, rollout check) costs.

Usage:
    python -m scripts.mcp_latency_baseline [--runs 40] [--projects 12] [--database-url URL]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
import uuid
from contextlib import contextmanager
from datetime import date, timedelta

import psycopg
from psycopg.rows import dict_row

from pmo_agents.config import settings
from pmo_agents.mcp_server import build_server
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.state_change_proposals import create_state_change_proposal

# The plan's backend targets (p95, seconds). Proposed, not promises.
TARGETS = {"what_needs_attention": 2, "open_ondatrace": 2, "get_project_status": 2, "get_attention_item": 3,
           "propose_change": 3, "prepare_portfolio_review": 5}


def seed(conn, projects: int) -> dict:
    org = str(conn.execute("INSERT INTO orgs (name, is_pilot, billing_exempt) VALUES ('Baseline Org', true, true) RETURNING id").fetchone()["id"])
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (f"baseline-{uuid.uuid4().hex[:8]}@example.com",)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user, org))
    ids = []
    for i in range(projects):
        pid = str(conn.execute(
            "INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, %s, 'finalized', %s) RETURNING id",
            (org, f"Project {i + 1:02d}", (date.today() + timedelta(days=30 + i * 7)).isoformat())).fetchone()["id"])
        ids.append(pid)
        for t in range(30):
            conn.execute("INSERT INTO tasks (project_id, title, status, due_date) VALUES (%s, %s, 'in_progress', %s)",
                         (pid, f"Task {t + 1}", date.today() + timedelta(days=t)))
        for m in range(4):
            conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, %s, %s, 'planned')",
                         (pid, f"Milestone {m + 1}", date.today() + timedelta(days=10 * (m + 1))))
        conn.execute("INSERT INTO status_reports (project_id, overall_status, narrative_summary) VALUES (%s, 'amber', 'Baseline status text.')", (pid,))
        conn.execute(
            "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, first_detected_date, still_open, suggested_action) "
            "VALUES (%s, 'r1', 'Delivery may slip.', 'schedule', 'high', CURRENT_DATE, true, 'Confirm the date.')", (pid,))
    for a, b in zip(ids, ids[1:]):
        conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description, confidence) "
                     "VALUES (%s, %s, %s, 'dependency', 'Waits on the earlier project.', 1.0)", (org, a, b))
    refresh_cross_project_findings(conn, org)
    proposals = []
    for pid in ids[:8]:
        message = str(conn.execute("INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'chat', 'x', 'The date will move.') RETURNING id", (org,)).fetchone()["id"])
        proposals.append(create_state_change_proposal(
            conn, org_id=org, project_id=pid, target_type="project", field_name="target_completion_date",
            proposed_value=(date.today() + timedelta(days=200)).isoformat(), current_value=None, rationale="Baseline.",
            evidence_refs=[{"source": "chat", "message_id": message}]))
    return {"org": org, "user": user, "projects": ids, "proposals": proposals}


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=40)
    parser.add_argument("--projects", type=int, default=12)
    parser.add_argument("--database-url", default=settings.test_database_url)
    args = parser.parse_args(argv)

    conn = psycopg.connect(args.database_url, row_factory=dict_row, autocommit=False)
    try:
        world = seed(conn, args.projects)

        @contextmanager
        def connect():
            yield conn

        server = build_server(connect=connect, identity=lambda: (world["org"], world["user"], frozenset({"read", "suggest"})))

        def call(tool, arguments=None):
            start = time.perf_counter()
            result = asyncio.run(server.call_tool(tool, arguments or {}))
            elapsed = time.perf_counter() - start
            return elapsed, json.loads(result.content[0].text)

        # Each scenario is a callable that runs the tool once; the proposal and review ones vary their input so nothing
        # is answered from the duplicate or idempotency paths.
        counter = iter(range(10_000))
        scenarios = {
            "what_needs_attention": lambda: call("what_needs_attention"),
            "open_ondatrace": lambda: call("open_ondatrace"),
            "get_project_status": lambda: call("get_project_status", {"project": "Project 03"}),
            "get_attention_item": lambda: call("get_attention_item", {"item_type": "proposal", "item_id": world["proposals"][next(counter) % 8]}),
            "propose_change": lambda: call("propose_change", {
                "project": f"Project {1 + next(counter) % args.projects:02d}", "field": "target_completion_date",
                "new_value": (date.today() + timedelta(days=300 + next(counter))).isoformat(), "reason": "Baseline run."}),
            "prepare_portfolio_review": lambda: call("prepare_portfolio_review", {
                "request_id": str(uuid.uuid4()), "period_start": (date.today() - timedelta(days=7)).isoformat(),
                "period_end": date.today().isoformat(), "title": "Baseline"}),
        }
        # Raise the shared limits' effect out of the way: this measures the tools, and the limits are tested elsewhere.
        settings.mcp_quota_enabled = False
        rows = []
        for name, run in scenarios.items():
            timings, errors = [], 0
            for _ in range(args.runs):
                elapsed, body = run()
                timings.append(elapsed)
                errors += int(isinstance(body, dict) and "error" in body)
            rows.append((name, timings, errors))

        print(f"Backend only, local database, {args.projects} projects, {args.runs} runs each (seconds)")
        print(f"{'tool':28s} {'p50':>7s} {'p95':>7s} {'max':>7s}  target p95  errors")
        for name, timings, errors in rows:
            p95 = percentile(timings, 0.95)
            flag = "" if p95 <= TARGETS[name] else "  OVER TARGET"
            print(f"{name:28s} {statistics.median(timings):7.3f} {p95:7.3f} {max(timings):7.3f}  {TARGETS[name]:>8d}s  {errors:>6d}{flag}")

        settings.mcp_quota_enabled = True
        with_governance = []
        for _ in range(args.runs):
            with_governance.append(call("get_project_status", {"project": "Project 03"})[0])
        settings.mcp_audit_salt = None
        print(f"\nget_project_status with shared limits on: p50 {statistics.median(with_governance):.3f}s, p95 {percentile(with_governance, 0.95):.3f}s")
    finally:
        conn.rollback()  # nothing is ever kept
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
