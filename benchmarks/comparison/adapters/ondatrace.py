"""Ondatrace in the comparison: the real pipeline, run on each checkpoint's evidence.

Nothing here re-implements Ondatrace's judgment. Each case gets its own scratch organization in a
LOCAL database (refused anywhere else), and each checkpoint goes through the same code the product
runs:

1. Evidence -> inbox messages, as if pasted or synced, each kept in the state Ondatrace records for it
   (_sync_evidence): edited, superseded, access withdrawn, deleted, or restored. The approved state of
   record -> active decisions (_sync_approved_state).
2. project_signal_agent.scan_inbox_for_project_signals sorts new messages and discovery groups them
   into candidate work (workspace_discovery).
3. A stand-in for the person who confirms discovered work: every proposed candidate is accepted --
   linked to the project discovery suggests, or created as a new active project. THIS IS A SIMULATED
   HUMAN STEP; the response says so in `notes`. A real pilot has a person here.
4. project_evidence.propose_from_project_evidence reads each project's new evidence into proposals
   (risks, issues, task changes) and checks for contradictions.
5. today_scan.run_checks: the same cross-project, conflict and review checks the worker runs every 30
   minutes; then the portfolio reasoning pass runs for every audience and decides what reaches
   Today (pmo_agents/portfolio_reasoning.py).
6. The findings are what Today would show this org's owner: AttentionView's queue, which already
   hides anything whose evidence the viewer can't read.

Citations map Ondatrace's evidence references (inbox message ids) back to the checkpoint's evidence
ids. Cost is the real model spend through CountingLLMClient. Usage:
    python scripts/comparison_harness.py run --command "python benchmarks/comparison/adapters/ondatrace.py" --label ondatrace ...
    python benchmarks/comparison/adapters/ondatrace.py --cleanup     # remove the scratch organizations
LLM_CLIENT and CONNECT can be swapped for tests.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from pmo_agents.config import settings  # noqa: E402
from pmo_agents.llm_client import CountingLLMClient  # noqa: E402
from pmo_agents.llm_router import default_client, light_model, main_model  # noqa: E402
from pmo_agents.llm_usage import cost_by_stage, estimated_cost_usd  # noqa: E402

ORG_PREFIX = "[comparison] "
AGENTS = ("project_signals", "risk", "status", "task_updates", "comms", "portfolio", "digest")
LLM_CLIENT = None  # tests set a fake
CONNECT = None     # tests set a connection factory
# Minute 0 of every case: the week the comparison suites' own text is set in (their sources say
# "7 Oct", "9 Oct"), so a source isn't stamped a month before the date it mentions -- Ondatrace
# rightly flags that mismatch, which made a replay artifact look like a finding. A packet may carry
# its own clock_start (the 120-day head-to-head starts on 1 Sep).
SIMULATED_START = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)


def _clock(packet: dict) -> datetime:
    start = datetime.fromisoformat(packet["clock_start"]) if packet.get("clock_start") else SIMULATED_START
    return start + timedelta(minutes=packet.get("minute", 0))
SIMULATED_STEP = "Discovered work was confirmed automatically, standing in for the person who confirms it in the product."


def _connect():
    if CONNECT is not None:
        return CONNECT()
    import psycopg
    from psycopg.rows import dict_row
    url = settings.database_url
    host = (urlsplit(url).hostname or "").lower()
    if settings.app_env != "local" or host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("The comparison only runs against a local database (APP_ENV=local, DATABASE_URL on localhost).")
    return psycopg.connect(url, row_factory=dict_row)


def _load(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _scratch_org(conn, case_id: str) -> dict:
    from pmo_agents.entitlements import grant_entitlement
    org_id = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot) VALUES (%s, true) RETURNING id",
        (f"{ORG_PREFIX}{case_id} {uuid.uuid4().hex[:8]}",),
    ).fetchone()["id"])
    user_id = str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id",
        (f"comparison-{uuid.uuid4().hex[:12]}@example.invalid",),
    ).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user_id, org_id))
    for agent in AGENTS:
        grant_entitlement(conn, org_id, agent)
    return {"org_id": org_id, "user_id": user_id, "messages": {}}


def _sync_evidence(conn, state: dict, packet: dict) -> None:
    """Mirrors the checkpoint's sources into the scratch org, each in the state Ondatrace would record:
    - new evidence -> a new inbox message, dated at the checkpoint's simulated time;
    - a known id whose text changed -> edited: the old message is superseded, the new wording is a new
      message (as a Slack edit is, connectors/slack_lifecycle.py);
    - unreadable -> access withdrawn (access_mode 'revoked');
    - superseded (edited, replaced under a new id) -> source_state 'superseded';
    - seen before but absent now -> deleted (source_state 'deleted');
    - and back to current and readable if a later checkpoint restores it."""
    from webapp.queries.suggestions import insert_inbox_message
    org_id, messages = state["org_id"], state["messages"]
    texts, retired = state.setdefault("texts", {}), state.setdefault("retired", {})
    unreadable = set(packet.get("unreadable_ids", packet.get("withdrawn_ids", [])))
    superseded = set(packet.get("superseded_ids", []))
    when = _clock(packet)

    def insert(e):
        message_id = insert_inbox_message(conn, org_id, "other", None, e["text"])
        conn.execute("UPDATE inbox_messages SET occurred_at = %s WHERE id = %s", (when, message_id))
        messages[e["id"]], texts[e["id"]] = message_id, e["text"]

    def mark(message_id, access_mode, source_state):
        conn.execute("UPDATE inbox_messages SET access_mode = %s, source_state = %s WHERE id = %s AND org_id = %s",
                     (access_mode, source_state, message_id, org_id))

    current = {e["id"]: e for e in packet["evidence"]}
    for eid, e in current.items():
        if eid not in messages:
            insert(e)
        elif texts.get(eid) != e["text"]:
            mark(messages[eid], "org", "superseded")
            retired[messages[eid]] = eid
            insert(e)
    for eid, message_id in messages.items():
        if eid in current:
            mark(message_id, "org", "current")
        elif eid in unreadable:
            mark(message_id, "revoked", "current")
        elif eid in superseded:
            mark(message_id, "org", "superseded")
        else:
            mark(message_id, "org", "deleted")


def _sync_approved_state(conn, state: dict, packet: dict) -> None:
    """The checkpoint's approved state of record becomes active decisions (decision_records), which is
    where Ondatrace keeps what was approved: one per field, superseded when its value changes and
    withdrawn when the field is gone. Earlier versions of this adapter dropped it, so Ondatrace judged
    "contradicts approved scope" cases without the approved scope."""
    from pmo_agents.decisions import create_decision
    org_id, approved = state["org_id"], state.setdefault("approved", {})
    wanted = {str(k): str(v) for k, v in (packet.get("approved_state") or {}).items()}
    for field, value in wanted.items():
        current = approved.get(field)
        if current and current["value"] == value:
            continue
        decision_id = create_decision(
            conn, org_id=org_id, decision_text=f"Approved: {field} is {value}", decision_key=f"approved:{field}",
            actor="approved state of record", supersedes_id=current["id"] if current else None,
        )
        approved[field] = {"id": decision_id, "value": value}
    for field in [f for f in approved if f not in wanted]:
        conn.execute("UPDATE decision_records SET status = 'withdrawn' WHERE id = %s", (approved.pop(field)["id"],))


def _confirm_discovered_work(conn, state: dict) -> int:
    """The simulated person: accept every proposed candidate (SIMULATED_STEP)."""
    from pmo_agents.workspace_discovery import (
        create_project_from_candidate, fetch_discovery_review, link_candidate_to_project,
    )
    org_id, user_id = state["org_id"], state["user_id"]
    confirmed = 0
    for candidate in fetch_discovery_review(conn, org_id, user_id)["candidates"]:
        with conn.transaction():
            if candidate.get("likely_project_id"):
                link_candidate_to_project(conn, org_id, str(candidate["id"]), str(candidate["likely_project_id"]), user_id)
            else:
                project_id = create_project_from_candidate(conn, org_id, str(candidate["id"]), user_id)
                conn.execute("UPDATE projects SET status = 'finalized', finalized_at = now() WHERE id = %s", (project_id,))
        confirmed += 1
    return confirmed


def _evidence_ids(refs, by_message: dict[str, str]) -> list[str]:
    found = []
    for ref in refs or []:
        if isinstance(ref, dict):
            eid = by_message.get(str(ref.get("inbox_message_id") or ref.get("message_id") or ""))
            if eid and eid not in found:
                found.append(eid)
    return found


def respond(packet: dict) -> dict:
    from pmo_agents import portfolio_reasoning, today_scan
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from pmo_agents.project_evidence import propose_from_project_evidence
    from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals

    meter = CountingLLMClient(LLM_CLIENT or default_client())
    state = _load(packet["state_path"])
    with _connect() as conn:
        if not state:
            state = _scratch_org(conn, packet["case_id"])
        org_id = state["org_id"]
        _sync_evidence(conn, state, packet)
        _sync_approved_state(conn, state, packet)
        scan = scan_inbox_for_project_signals(conn, org_id, llm_client=meter)
        rescanned = bool(scan.get("errors"))
        if rescanned:
            # A message that failed to sort stays unreviewed and is retried by the next scheduled scan
            # (within 30 minutes in the product), so retry it once, as that scan would.
            scan = scan_inbox_for_project_signals(conn, org_id, llm_client=meter)
        if scan.get("errors"):
            # An unavailable model must not turn a failed checkpoint into an empty findings list.
            from pmo_agents.llm_client import LLMAuthenticationError
            if any("AI authentication failed (HTTP 401)" in str(e) for e in scan["errors"].values()):
                raise LLMAuthenticationError("AI authentication failed (HTTP 401) during the comparison scan.")
            raise RuntimeError("Ondatrace comparison scan failed; no checkpoint result was produced.")
        confirmed = _confirm_discovered_work(conn, state)
        for row in conn.execute("SELECT id FROM projects WHERE org_id = %s AND status = 'finalized'", (org_id,)).fetchall():
            propose_from_project_evidence(conn, org_id, str(row["id"]), llm_client=meter, viewer_user_id=state["user_id"])
        today_scan.run_checks(conn, org_id)
        now = _clock(packet)
        passes = portfolio_reasoning.run_all(conn, org_id, llm_client=meter, now=now)
        reasoning_retried = bool(passes["errors"])
        if reasoning_retried:
            # A pass that failed (an overloaded or rate-limited model, a malformed reply) is retried by
            # the next scheduled run in the product, so retry it once, as that run would. Passes that
            # succeeded are skipped as unchanged and cost nothing.
            passes = portfolio_reasoning.run_all(conn, org_id, llm_client=meter, now=now)
        if passes["errors"]:
            kinds = sorted({str(e).split(":")[0][:60] for e in passes["errors"].values()})
            raise RuntimeError(f"Ondatrace portfolio reasoning failed twice ({', '.join(kinds)}); "
                               "no checkpoint result was produced.")
        # What Today lists at this point in the replay (quiet items fold out, judged on the replay's clock).
        queue = AttentionView(conn, org_id, state["user_id"], as_of=now).queue(limit=50)
        conn.commit()

    by_message = {**state.get("retired", {}), **{v: k for k, v in state["messages"].items()}}
    readable = {e["id"] for e in packet["evidence"]}
    findings = []
    for item in queue:
        source = item.get("proposal") or item
        refs = source.get("evidence_refs") if isinstance(source, dict) else None
        summary = " ".join(str(x) for x in (item.get("headline"), item.get("why"), item.get("action")) if x)
        findings.append({
            "id": f"{item.get('detail_type', 'item')}:{item['id']}",
            "summary": summary[:600],
            "evidence_ids": [e for e in _evidence_ids(refs, by_message) if e in readable],
            # Details for scripts/comparison_replay.py, so code-side filters can be tried on a saved run
            # without paying for another one. Not shown to the judge.
            "meta": {
                "kind": item.get("kind"), "severity": item.get("severity"), "detail_type": item.get("detail_type"),
                "first_observed_at": str(item.get("first_observed_at") or item.get("opened_at") or ""),
                "threatens": next((r["threatens"] for r in (item.get("evidence_refs") or [])
                                   if isinstance(r, dict) and isinstance(r.get("threatens"), dict)), None),
            },
        })
    Path(packet["state_path"]).write_text(json.dumps(state))
    usage = meter.usage
    return {
        "findings": findings, "actions": [],
        "cost_usd": round(estimated_cost_usd(usage["input_tokens"], usage["output_tokens"], usage["web_searches"]), 6),
        "llm_usage": usage,
        "cost_by_stage_usd": {
            row["stage"]: round(row["cost_usd"], 8) for row in cost_by_stage(usage)
        },
        "notes": " ".join(n for n in (
            SIMULATED_STEP if confirmed else "",
            "Some messages failed to sort and were retried, as the next scheduled scan would." if rescanned else "",
            "A reasoning pass failed and was retried, as the next scheduled run would." if reasoning_retried else "",
        ) if n),
        "model": f"main {main_model()}, light {light_model()}",
        # Counts only: what each reasoning pass held back in code and why, so a missing finding can be
        # traced to the model or to a check without paying for another run. Not shown to the judge.
        "diagnostics": {audience: {k: p[k] for k in ("open", "resolved", "dropped", "held_back", "skipped") if k in p}
                        for audience, p in passes["passes"].items()},
    }


def cleanup() -> int:
    """Deletes every scratch organization this adapter made (and its throwaway users)."""
    with _connect() as conn:
        orgs = [r["id"] for r in conn.execute("SELECT id FROM orgs WHERE name LIKE %s", (ORG_PREFIX + "%",)).fetchall()]
        conn.execute("DELETE FROM users WHERE email LIKE 'comparison-%%@example.invalid'")
        conn.execute("DELETE FROM orgs WHERE id = ANY(%s)", (orgs,))
        conn.commit()
    return len(orgs)


if __name__ == "__main__":
    if sys.argv[1:] == ["--cleanup"]:
        print(f"Removed {cleanup()} scratch organizations.")
    else:
        print(json.dumps(respond(json.loads(sys.stdin.read()))))
