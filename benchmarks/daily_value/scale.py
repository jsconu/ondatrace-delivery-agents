"""Increasing-size diagnostic of the real reviewed-history memory reader.

Local database only, transaction rolled back even on failure. No model calls.
Python traced allocations and SQL client timing are not total server RSS/CPU.
"""
from __future__ import annotations

import json
import statistics
import time
import tracemalloc
from datetime import datetime, timezone

from scripts import longitudinal_memory_scale as existing
from pmo_agents.portfolio_intelligence.longitudinal_memory import build_memory


class MeasuredCursor:
    def __init__(self, inner, owner):
        self.inner, self.owner = inner, owner

    def fetchall(self):
        rows = self.inner.fetchall()
        self.owner.rows += len(rows)
        return rows

    def fetchmany(self, size):
        rows = self.inner.fetchmany(size)
        self.owner.rows += len(rows)
        return rows

    def fetchone(self):
        row = self.inner.fetchone()
        self.owner.rows += row is not None
        return row

    def __getattr__(self, name):
        return getattr(self.inner, name)


class MeasuredConnection:
    def __init__(self, inner):
        self.inner = inner
        self.reset()

    def reset(self):
        self.calls, self.rows, self.execute_ms = 0, 0, 0.

    def execute(self, *args, **kwargs):
        started = time.perf_counter()
        cursor = self.inner.execute(*args, **kwargs)
        self.execute_ms += (time.perf_counter() - started) * 1000
        self.calls += 1
        return MeasuredCursor(cursor, self)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def seed(conn, rows, years):
    # Reuse the production diagnostic's org/user/project setup and 100 records.
    org, user = existing._seed(conn, rows=100, years=years)
    if rows > 100:
        conn.execute("""WITH projects AS (
            SELECT id,row_number() OVER (ORDER BY project_name) AS n FROM projects WHERE org_id=%s
        ), inserted AS (
            INSERT INTO state_change_proposals(org_id,project_id,target_type,target_id,field_name,
                proposed_value,current_value,rationale,status,reviewed_by,reviewed_at)
            SELECT %s,p.id,'project',p.id,
                CASE WHEN i %% 3=0 THEN 'owner' ELSE 'target_completion_date' END,
                to_jsonb(CASE WHEN i %% 3=0 THEN 'Owner ' || (i %% 40)::text
                  ELSE (current_date + (i %% 45)::int + 7)::text END),
                'null'::jsonb,'Synthetic scale diagnostic history','accepted','scale-diagnostic',
                now() - (%s * interval '365 days') + ((i::float / %s) * %s * interval '365 days')
            FROM generate_series(101,%s) AS i JOIN projects p ON p.n=(i %% 12)+1
            RETURNING id,project_id,reviewed_at
        ) INSERT INTO decision_records(org_id,project_id,decision_text,actor,decided_at,status,
                                       evidence_refs,linked_change_proposal_ids)
            SELECT %s,project_id,'Synthetic reviewed change','scale-diagnostic',reviewed_at,
                   'active','[]'::jsonb,jsonb_build_array(id::text) FROM inserted""",
                     (org, org, years, rows + 1, years, rows, org))
        conn.execute("ANALYZE state_change_proposals")
        conn.execute("ANALYZE decision_records")
    return org, user


def measure(rows=1000, years=3, repeat=3):
    if type(rows) is not int or rows < 100 or type(years) is not int or years < 1 or type(repeat) is not int or repeat < 1:
        raise ValueError("Rows >=100, years >=1 and repeats >=1 required")
    conn = existing._connect()  # existing guard rejects remote/non-local databases
    traced = False
    try:
        org, user = seed(conn, rows, years)
        as_of = datetime.now(timezone.utc)
        measured = MeasuredConnection(conn)
        started = time.perf_counter()
        build_memory(measured, org, user, as_of=as_of)  # warm outside traced samples
        warm_ms = (time.perf_counter() - started) * 1000
        samples = []
        for _ in range(repeat):
            measured.reset()
            tracemalloc.start()
            traced = True
            started = time.perf_counter()
            memory = build_memory(measured, org, user, as_of=as_of)
            wall_ms = (time.perf_counter() - started) * 1000
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            traced = False
            payload = json.dumps(memory, default=str).encode()
            samples.append({"wall_ms": round(wall_ms, 3), "sql_execute_ms": round(measured.execute_ms, 3),
                            "sql_calls": measured.calls, "rows_fetched": measured.rows,
                            "python_peak_bytes": peak, "returned_json_bytes": len(payload),
                            "context_tokens_chars_div_4": len(payload.decode()) / 4,
                            "approval_count": memory["approval_count"],
                            "patterns": len(memory.get("patterns", [])), "connections": len(memory.get("connections", []))})
        plans = existing._core_plans(conn, org, as_of)
        # Existing diagnostic adds nested buffer counts, which aren't additive.
        # Retain useful execution/index info without reporting that sum as I/O.
        for plan in plans.values():
            plan.pop("shared_hit_blocks", None)
            plan.pop("shared_read_blocks", None)
        return {"rows_seeded": rows, "years": years, "projects": 12, "samples": samples,
                "median_wall_ms": statistics.median(s["wall_ms"] for s in samples),
                "max_python_peak_bytes": max(s["python_peak_bytes"] for s in samples), "untraced_warm_read_ms": round(warm_ms, 3), "plans": plans}
    finally:
        if traced:
            tracemalloc.stop()
        conn.rollback()
        conn.close()


def matrix(sizes=(1000, 5000, 20000), years=3, repeat=3):
    values = [measure(rows, years, repeat) for rows in sizes]
    first = values[0]
    return {"kind": "reviewed-memory-scale-matrix", "model_api_calls": 0, "sizes": values,
            "growth": [{"rows": r["rows_seeded"], "row_multiple": r["rows_seeded"] / first["rows_seeded"],
                        "latency_multiple": r["median_wall_ms"] / first["median_wall_ms"] if first["median_wall_ms"] else None,
                        "allocation_multiple": r["max_python_peak_bytes"] / first["max_python_peak_bytes"] if first["max_python_peak_bytes"] else None}
                       for r in values],
            "limitations": ["Local warmed synthetic histories across 12 projects; not production SLAs.",
                            "Each size seeds approved changes plus linked decisions and rolls them back.",
                            "Tracemalloc measures Python allocations during reads, not database/server memory or native client buffers.",
                            "Traced sample wall times include allocation instrumentation; the first untraced warm read is reported separately.",
                            "SQL execute time includes client and transport overhead; fetch/aggregation time remains in wall time.",
                            "Returned JSON is measured; chars/4 is a rough context estimate, not vendor tokenization.",
                            "This tests reviewed-history memory, not portfolio_facts selection or real-model reasoning."]}
