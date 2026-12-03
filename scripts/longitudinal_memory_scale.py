"""Measure multi-year longitudinal-memory read cost on a local scratch dataset.

This is a diagnostic, not a CI latency gate. It creates a temporary organization, seeds accepted
state-change history plus linked decisions over several years, runs the real viewer-scoped
build_memory() reader, captures PostgreSQL EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) for the two core
history lookups, then rolls the whole scratch dataset back. Nothing is persisted.

Usage:
    APP_ENV=local DATABASE_URL=postgresql://...localhost... \
      python scripts/longitudinal_memory_scale.py --rows 5000 --years 3 --repeat 5 \
      --out /tmp/longitudinal-scale.json

Use a representative local PostgreSQL database with migration 112 applied. Compare repeated reports
over time; do not turn one machine's latency into a hard product SLA or a brittle planner-name test.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from pmo_agents.config import settings  # noqa: E402
from pmo_agents.portfolio_intelligence.longitudinal_memory import BATCH_SIZE, FIELDS, LINKED_DECISIONS_SQL, linked_decision_params, build_memory  # noqa: E402

SCRATCH_PREFIX = "[memory-scale] "


def _local_database_url() -> str:
    url = settings.database_url
    host = (urlsplit(url).hostname or "").lower()
    if settings.app_env != "local" or host not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit(
            "Longitudinal scale diagnostics only run against a local database "
            "(APP_ENV=local and DATABASE_URL on localhost)."
        )
    return url


def _connect():
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(_local_database_url(), row_factory=dict_row)


def _seed(conn, *, rows: int, years: int) -> tuple[str, str]:
    """Create a realistic-enough multi-project accepted-change history inside the current tx."""
    org_id = str(conn.execute(
        "INSERT INTO orgs(name, is_pilot) VALUES (%s, false) RETURNING id",
        (f"{SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}",),
    ).fetchone()["id"])
    user_id = str(conn.execute(
        "INSERT INTO users(email, password_hash) VALUES (%s, 'diagnostic') RETURNING id",
        (f"memory-scale-{uuid.uuid4().hex[:12]}@example.invalid",),
    ).fetchone()["id"])
    conn.execute(
        "INSERT INTO user_orgs(user_id, org_id, is_owner) VALUES (%s, %s, true)",
        (user_id, org_id),
    )

    projects = []
    for i in range(12):
        projects.append(str(conn.execute(
            """INSERT INTO projects(org_id, project_name, status, operating_mode)
               VALUES (%s, %s, 'finalized', 'coaching') RETURNING id""",
            (org_id, f"Scale Project {i + 1:02d}"),
        ).fetchone()["id"]))

    end = datetime.now(timezone.utc)
    start = end - timedelta(days=max(1, years) * 365)
    span_seconds = max(1.0, (end - start).total_seconds())
    fields = tuple(FIELDS)
    for i in range(rows):
        project_id = projects[i % len(projects)]
        field = fields[i % len(fields)]
        reviewed_at = start + timedelta(seconds=span_seconds * (i + 1) / (rows + 1))
        if field in {"target_completion_date", "due_date"}:
            value = (reviewed_at.date() + timedelta(days=(i % 45) + 7)).isoformat()
        else:
            value = f"Owner {i % 40:02d}"
        proposal_id = str(conn.execute(
            """INSERT INTO state_change_proposals(
                   org_id, project_id, target_type, target_id, field_name,
                   proposed_value, current_value, rationale, status, reviewed_by, reviewed_at
               )
               VALUES (%s, %s, 'project', %s, %s, %s::jsonb, 'null'::jsonb,
                       'Synthetic scale diagnostic history', 'accepted', 'scale-diagnostic', %s)
               RETURNING id""",
            (org_id, project_id, project_id, field, json.dumps(value), reviewed_at),
        ).fetchone()["id"])
        conn.execute(
            """INSERT INTO decision_records(
                   org_id, project_id, decision_text, actor, decided_at, status,
                   evidence_refs, linked_change_proposal_ids
               )
               VALUES (%s, %s, 'Synthetic reviewed change', 'scale-diagnostic', %s, 'active',
                       '[]'::jsonb, %s::jsonb)""",
            (org_id, project_id, reviewed_at, json.dumps([proposal_id])),
        )
    conn.execute("ANALYZE state_change_proposals")
    conn.execute("ANALYZE decision_records")
    return org_id, user_id


def _explain(conn, sql: str, params: tuple) -> dict:
    row = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params).fetchone()
    plan = row[0] if 0 in row else next(iter(row.values()))
    if isinstance(plan, str):
        plan = json.loads(plan)
    return plan[0]


def _walk_plan(node: dict):
    yield node
    for child in node.get("Plans") or []:
        yield from _walk_plan(child)


def _plan_summary(explain: dict) -> dict:
    nodes = list(_walk_plan(explain["Plan"]))
    indexes = sorted({n.get("Index Name") for n in nodes if n.get("Index Name")})
    return {
        "planning_ms": explain.get("Planning Time"),
        "execution_ms": explain.get("Execution Time"),
        "top_node": explain["Plan"].get("Node Type"),
        "node_types": sorted({n.get("Node Type") for n in nodes if n.get("Node Type")}),
        "indexes": indexes,
        "shared_hit_blocks": sum(int(n.get("Shared Hit Blocks") or 0) for n in nodes),
        "shared_read_blocks": sum(int(n.get("Shared Read Blocks") or 0) for n in nodes),
        "rows": explain["Plan"].get("Actual Rows"),
    }


def _core_plans(conn, org_id: str, as_of: datetime) -> dict:
    history_sql = """SELECT s.id, s.project_id, s.reviewed_at
        FROM state_change_proposals s
        WHERE s.org_id=%s AND s.status='accepted' AND s.reviewed_at IS NOT NULL
          AND s.reviewed_at <= %s AND s.target_type IN ('task','project')
          AND (s.target_type='project' OR s.target_id IS NOT NULL)
          AND s.field_name=ANY(%s::text[])
        ORDER BY s.reviewed_at,s.id LIMIT %s"""
    history = _explain(conn, history_sql, (org_id, as_of, list(FIELDS), BATCH_SIZE))

    ids = [str(r["id"]) for r in conn.execute(
        """SELECT id FROM state_change_proposals
           WHERE org_id=%s AND status='accepted' AND reviewed_at IS NOT NULL
           ORDER BY reviewed_at,id LIMIT %s""",
        (org_id, BATCH_SIZE),
    ).fetchall()]
    decisions = _explain(conn, LINKED_DECISIONS_SQL, linked_decision_params(org_id, ids))
    return {"approved_history_first_page": _plan_summary(history), "linked_decisions": _plan_summary(decisions)}


def run(*, rows: int, years: int, repeat: int) -> dict:
    if rows < 100:
        raise ValueError("--rows must be at least 100")
    if years < 1:
        raise ValueError("--years must be at least 1")
    if repeat < 1:
        raise ValueError("--repeat must be at least 1")

    conn = _connect()
    try:
        org_id, user_id = _seed(conn, rows=rows, years=years)
        as_of = datetime.now(timezone.utc)

        # Warm once so the reported repetitions are not dominated by import/first-touch effects.
        warm = build_memory(conn, org_id, user_id, as_of=as_of)
        timings = []
        last = warm
        for _ in range(repeat):
            started = time.perf_counter()
            last = build_memory(conn, org_id, user_id, as_of=as_of)
            timings.append((time.perf_counter() - started) * 1000)

        report = {
            "kind": "longitudinal-memory-local-scale",
            "rows_seeded": rows,
            "years": years,
            "projects": 12,
            "repeat": repeat,
            "build_memory_ms": {
                "runs": [round(x, 3) for x in timings],
                "median": round(statistics.median(timings), 3),
                "max": round(max(timings), 3),
            },
            "memory_result": {
                "approval_count": last.get("approval_count"),
                "patterns": len(last.get("patterns") or []),
                "connections": len(last.get("connections") or []),
                "risk_events": last.get("risk_event_count"),
                "outcomes": last.get("outcome_count"),
            },
            "plans": _core_plans(conn, org_id, as_of),
            "notes": [
                "Scratch data is rolled back; no diagnostic rows persist.",
                "EXPLAIN ANALYZE executes the measured SELECTs.",
                "This is a local-machine diagnostic, not a production SLA.",
            ],
        }
        return report
    finally:
        # The entire scratch org, user and generated history disappear even if measurement fails.
        conn.rollback()
        conn.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rows", type=int, default=5000)
    p.add_argument("--years", type=int, default=3)
    p.add_argument("--repeat", type=int, default=5)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    report = run(rows=a.rows, years=a.years, repeat=a.repeat)
    rendered = json.dumps(report, indent=2, default=str) + "\n"
    if a.out:
        a.out.write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
