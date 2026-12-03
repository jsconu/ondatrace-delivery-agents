"""Example request and response for every assistant tool (MCP-10), recorded from the real server path.

Seeds a small fictional organization inside a transaction that is ALWAYS rolled back (test database by default, never
production), calls each tool as its Owner and writes docs/implementation/mcp-contract/examples.json. IDs are replaced by
stable placeholders (<id-1>, <id-2>, ...) and long lists/text are shortened so the file reads as documentation.
No model call, nothing kept.

    python -m scripts.mcp_examples [--database-url URL]

tests/test_mcp_contract.py checks that every tool has an example and that each example request still satisfies the
tool's current input schema, so the examples cannot silently drift from the contract. Re-run this after changing tools.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from pmo_agents.config import settings
from pmo_agents.mcp_contract import REPO_ROOT
from pmo_agents.state_change_proposals import create_state_change_proposal

EXAMPLES_PATH = REPO_ROOT / "docs" / "implementation" / "mcp-contract" / "examples.json"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MAX_LIST, _MAX_TEXT = 3, 400


def _today():
    return datetime.now(UTC).date()


def seed(conn) -> dict:
    """Three projects, a dependency, open risks, tasks, milestones and one pending date proposal with chat evidence."""
    org = str(conn.execute("INSERT INTO orgs (name, is_pilot, billing_exempt) VALUES ('Example Org', true, true) RETURNING id").fetchone()["id"])
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id",
                            (f"pm-{uuid.uuid4().hex[:8]}@example.com",)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user, org))
    projects = {}
    for i, name in enumerate(["Payments API", "Mobile Release", "Data Migration"]):
        pid = str(conn.execute(
            "INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, %s, 'finalized', %s) RETURNING id",
            (org, name, (_today() + timedelta(days=45 + 21 * i)).isoformat())).fetchone()["id"])
        projects[name] = pid
        for t, title in enumerate(["Design review", "Build", "Test sign-off"]):
            conn.execute("INSERT INTO tasks (project_id, title, status, due_date) VALUES (%s, %s, 'in_progress', %s)",
                         (pid, title, _today() + timedelta(days=7 * (t + 1))))
        conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, 'Beta', %s, 'planned')",
                     (pid, _today() + timedelta(days=30 + 21 * i)))
        conn.execute("INSERT INTO status_reports (project_id, overall_status, narrative_summary) VALUES (%s, 'amber', %s)",
                     (pid, f"{name}: vendor sandbox access is late."))
        conn.execute(
            "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, first_detected_date, still_open, suggested_action) "
            "VALUES (%s, 'vendor-sandbox', 'Vendor sandbox access may slip the build by a week.', 'schedule', 'high', CURRENT_DATE, true, "
            "'Confirm the sandbox date with the vendor.')", (pid,))
    conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description, confidence) "
                 "VALUES (%s, %s, %s, 'dependency', 'Mobile Release needs the Payments API.', 1.0)",
                 (org, projects["Payments API"], projects["Mobile Release"]))
    message = str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'chat', 'Priya', "
        "'The vendor says sandbox access moves out two weeks, so the API date will slip.') RETURNING id", (org,)).fetchone()["id"])
    proposal = create_state_change_proposal(
        conn, org_id=org, project_id=projects["Payments API"], target_type="project", field_name="target_completion_date",
        proposed_value=(_today() + timedelta(days=59)).isoformat(), current_value=None,
        rationale="Vendor sandbox access moved out two weeks.", evidence_refs=[{"source": "chat", "message_id": message}])
    return {"org": org, "user": user, "projects": projects, "proposal": str(proposal)}


def _shorten(value):
    if isinstance(value, list):
        kept = [_shorten(v) for v in value[:_MAX_LIST]]
        return kept
    if isinstance(value, dict):
        return {k: _shorten(v) for k, v in value.items()}
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        return value[:_MAX_TEXT] + " ..."
    return value


class _Ids:
    """Replace every UUID with a placeholder that stays the same wherever that ID appears."""
    def __init__(self):
        self.seen: dict[str, str] = {}

    def __call__(self, value):
        text = json.dumps(value, ensure_ascii=False)
        def swap(m):
            return self.seen.setdefault(m.group(0), f"<id-{len(self.seen) + 1}>")
        return json.loads(_UUID.sub(swap, text))


def record(database_url: str) -> dict:
    conn = psycopg.connect(database_url, row_factory=dict_row, autocommit=False)
    quota = settings.mcp_quota_enabled
    decide = settings.mcp_decide_enabled
    try:
        from pmo_agents.mcp_server import build_server

        world = seed(conn)

        @contextmanager
        def connect():
            yield conn

        server = build_server(connect=connect, identity=lambda: (world["org"], world["user"], frozenset({"read", "suggest", "decide"})))
        settings.mcp_decide_enabled = True  # shown as a person who chose the decide permission would see it
        settings.mcp_quota_enabled = False  # examples show the tools; limits have their own tests and glossary entry
        ids, out = _Ids(), {}

        def call(tool, arguments=None):
            arguments = arguments or {}
            result = asyncio.run(server.call_tool(tool, arguments))
            body = json.loads(result.content[0].text)
            from jsonschema import Draft202012Validator
            from pmo_agents.mcp_payloads import decoded_schema
            Draft202012Validator(decoded_schema(tool)).validate(body)
            out[tool] = ids({"request": arguments, "response": _shorten(body)})
            return body

        today = _today()
        call("open_ondatrace")
        call("what_needs_attention")
        call("get_attention_item", {"item_type": "proposal", "item_id": world["proposal"]})
        call("get_decision_history")
        call("get_source_health")
        call("list_projects")
        call("get_project_status", {"project": "Payments API"})
        call("get_fact_history", {"fact_key": "target_completion_date"})
        call("get_product_help", {"query": "connect an assistant"})
        host_note = call("submit_host_evidence", {
            "project_id": world["projects"]["Payments API"], "host": "claude",
            "provider": "jira", "observation": "The fictional vendor confirmed a new review date.",
            "request_id": str(uuid.uuid4()),
        })
        call("list_host_evidence")
        if host_note.get("evidence_id"):
            call("delete_host_evidence", {"evidence_id": host_note["evidence_id"]})
        else:
            # An unsuccessful example still needs a typed error response for every tool.
            call("delete_host_evidence", {"evidence_id": str(uuid.uuid4())})
        call("add_signal", {"text": "Priya: vendor confirmed sandbox access on the 20th.", "source": "chat"})
        call("propose_change", {"project": "Mobile Release", "field": "target_completion_date",
                                "new_value": (today + timedelta(days=80)).isoformat(),
                                "reason": "Waits on the Payments API, which is slipping two weeks."})
        call("rate_item", {"item_type": "proposal", "item_id": world["proposal"], "useful": True})
        # A team organization: the typed refusal (a free account's Claude creates its one project with this).
        call("create_project", {"name": "Customer Portal Launch"})
        call("schedule_review", {"item_type": "proposal", "item_id": world["proposal"],
                                 "review_on": (today + timedelta(days=7)).isoformat(), "reason": "Check after the vendor call."})
        case = call("create_support_case", {"summary": "Card shows no projects", "description": "The workspace card is empty for me.",
                                            "request_id": str(uuid.uuid4())})
        case_id = case["id"]
        call("get_my_support_cases")
        call("add_support_case_detail", {"case_id": case_id, "body": "It happens in Chrome and Edge.", "request_id": str(uuid.uuid4())})
        call("get_support_case", {"case_id": case_id})
        review = call("prepare_portfolio_review", {"request_id": str(uuid.uuid4()), "period_start": (today - timedelta(days=7)).isoformat(),
                                                   "period_end": today.isoformat(), "title": "Weekly portfolio review"})
        review_id, series_id = review["id"], review["series_id"]
        call("list_portfolio_reviews")
        call("get_portfolio_review", {"review_id": review_id})
        call("get_latest_portfolio_review", {"series_id": series_id})
        call("get_triage_status")
        call("get_triage_targets", {"project_id": world["projects"]["Payments API"]})
        claim = call("claim_triage_updates", {"request_id": str(uuid.uuid4())})
        first = claim["items"][0]
        call("read_triage_chunk", {"lease_id": first["lease_id"], "source_revision": first["source_revision"], "chunk_index": 0})
        call("submit_triage_result", {"lease_id": first["lease_id"], "request_id": str(uuid.uuid4()),
                                      "source_revision": first["source_revision"], "outcome": "no_supported_change",
                                      "reason": "Confirms the date already proposed; nothing new to change."})
        sources = call("read_portfolio_sources")
        call("submit_portfolio_findings", {"snapshot": sources["snapshot"], "request_id": str(uuid.uuid4()),
                                           "report": {"insights": []}})
        call("decide_proposal", {"proposal_id": world["proposal"], "decision": "defer",
                                 "expected_org_id": world["org"], "expected_user_id": world["user"]})
        from pmo_agents.project_members import set_project_member
        project = world["projects"]["Payments API"]
        set_project_member(conn, world["org"], project, world["user"], "manager")
        identity = {"expected_org_id": world["org"], "expected_user_id": world["user"]}
        call("forecast_date", {**identity, "project_id": project, "mode": "preview",
             "current_date": (today + timedelta(days=45)).isoformat(), "new_date": (today + timedelta(days=48)).isoformat()})
        recipient = str(conn.execute("INSERT INTO users(email,password_hash) VALUES(%s,'x') RETURNING id",
            (f"reviewer-{uuid.uuid4().hex[:8]}@example.com",)).fetchone()["id"])
        conn.execute("INSERT INTO user_orgs(user_id,org_id,can_access_portfolio) VALUES(%s,%s,true)", (recipient,world["org"]))
        set_project_member(conn, world["org"], project, recipient, "member")
        finding = str(conn.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,affected_project_ids) "
            "VALUES(%s,'outcome_follow_up','Check the forecast','The supplier reported a delay.',%s::jsonb) RETURNING id",
            (world["org"], json.dumps([project]))).fetchone()["id"])
        call("request_date_check", {**identity, "finding_id": finding, "recipient_id": recipient,
             "review_on": (today + timedelta(days=2)).isoformat(), "question": "Can you verify the due date?",
             "request_id": str(uuid.uuid4())})
        call("prepare_followup_message", {**identity, "finding_id": finding, "connection_id": str(uuid.uuid4()),
             "transport": "outlook", "destination": "owner@example.com", "subject": "Please check the date",
             "body": "Which date should the team use?", "request_id": str(uuid.uuid4())})
        call("send_followup_message", {**identity, "draft_id": str(uuid.uuid4())})
        call("calendar_invite_link", {**identity, "finding_id": finding, "provider": "outlook",
             "title": "Review the delivery date", "purpose": "Confirm which date the team will use.",
             "invitees": "owner@example.com"})
        call("schedule_followup_meeting", {**identity, "finding_id":finding,"connection_id":str(uuid.uuid4()),
             "title":"Review the delivery date","agenda":"Confirm which date the team will use.",
             "start_at":(datetime.now(UTC)+timedelta(days=2)).isoformat(),"duration":30,
             "invitees":"owner@example.com","request_id":str(uuid.uuid4())})
        call("record_jira_date_reply", {**identity, "finding_id":finding,"comparison":"previous comparison","outcome":"jira",
             "reason":"Confirmed by the issue assignee.","request_id":str(uuid.uuid4())})
        call("get_smartsheet_permissions", {**identity, "finding_id":finding})
        return {"generated": today.isoformat(),
                "note": "Recorded from a fictional organization through the real server path; IDs are placeholders and "
                        "lists are shortened. Responses are JSON text in one content block. An `error` response is a "
                        "real answer the tool gives in that situation (see mcp-errors.md).",
                "examples": dict(sorted(out.items()))}
    finally:
        settings.mcp_quota_enabled = quota
        settings.mcp_decide_enabled = decide
        try:
            conn.rollback()
        finally:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database-url", default=settings.test_database_url)
    parser.add_argument("--out", type=Path, default=EXAMPLES_PATH)
    args = parser.parse_args(argv)
    data = record(args.database_url)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    errors = [t for t, e in data["examples"].items() if isinstance(e["response"], dict) and "error" in e["response"]]
    print(f"Wrote {len(data['examples'])} examples to {args.out}.")
    if errors:
        print("These examples show an error response: " + ", ".join(errors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
