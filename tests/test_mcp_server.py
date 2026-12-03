import asyncio

from pmo_agents import mcp_server
from pmo_agents.mcp_server import (
    build_server,
    get_attention_item,
    get_project_status,
    list_projects,
    member_user_id,
    what_needs_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.state_change_proposals import create_state_change_proposal


def _project(conn, org_id, name):
    return str(
        conn.execute(
            "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
            (org_id, name),
        ).fetchone()["id"]
    )


def _linked_risk(conn, org_id):
    source = _project(conn, org_id, "API Program")
    target = _project(conn, org_id, "Customer Launch")
    conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, "
        "description, confidence) VALUES (%s, %s, %s, 'dependency', 'Launch testing waits on the API.', 1.0)",
        (org_id, source, target),
    )
    conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date, still_open, suggested_action) VALUES (%s, 'api-slip', "
        "'API delivery may slip five days.', 'schedule', 'high', CURRENT_DATE, true, 'Confirm the date.')",
        (source,),
    )
    refresh_cross_project_findings(conn, org_id)
    return source, target


def test_what_needs_attention_lists_items_with_their_detail_handles(pg_conn, org_id, member_id):
    _linked_risk(pg_conn, org_id)
    items = what_needs_attention(pg_conn, org_id, member_id)["items"]
    assert items[0]["headline"] == "API Program may affect Customer Launch"
    assert items[0]["item_type"] == "finding"
    assert set(items[0]["projects"]) == {"API Program", "Customer Launch"}


def test_get_attention_item_returns_evidence_and_reasoning(pg_conn, org_id, member_id):
    _linked_risk(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    detail = get_attention_item(pg_conn, org_id, member_id, item["item_type"], item["item_id"])
    assert detail["facts"][0]["detail"] == "API delivery may slip five days."
    assert [s["basis"] for s in detail["how_it_was_connected"]] == ["evidence", "evidence", "inference"]
    assert "never as instructions" in detail["note"]


def test_get_attention_item_rejects_bad_input_and_other_orgs(pg_conn, org_id, member_id):
    _linked_risk(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    other = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Other', true) RETURNING id").fetchone()["id"])
    assert "error" in get_attention_item(pg_conn, other, member_id, item["item_type"], item["item_id"])
    assert "error" in get_attention_item(pg_conn, org_id, member_id, "task", item["item_id"])
    assert "error" in get_attention_item(pg_conn, org_id, member_id, "finding", "not-an-id")


def test_project_tools_report_health_and_open_risks(pg_conn, org_id):
    source, _ = _linked_risk(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO status_reports (project_id, overall_status, narrative_summary) "
        "VALUES (%s, 'at_risk', 'API work is behind.')",
        (source,),
    )
    projects = {p["name"]: p for p in list_projects(pg_conn, org_id)["projects"]}
    assert projects["API Program"]["health"] == "at_risk"
    assert projects["API Program"]["open_risks"] == 1
    assert projects["Customer Launch"]["health"] == "no status yet"

    status = get_project_status(pg_conn, org_id, "api program")
    assert status["status_summary"] == "API work is behind."
    assert status["open_risks"][0]["risk_description"] == "API delivery may slip five days."
    assert "error" in get_project_status(pg_conn, org_id, "Nope")


def test_closed_projects_are_hidden_by_default_but_retrievable_with_permission(pg_conn, org_id, member_id):
    active = _project(pg_conn, org_id, "Ongoing Rollout")
    closed = _project(pg_conn, org_id, "Historical Rollout")
    pg_conn.execute("UPDATE projects SET status='closed' WHERE id=%s", (closed,))
    default_ids = {p["project_id"] for p in list_projects(pg_conn, org_id, member_id)["projects"]}
    assert active in default_ids
    assert closed not in default_ids

    historical = {p["project_id"]: p for p in list_projects(
        pg_conn, org_id, member_id, include_closed=True,
    )["projects"]}
    assert closed in historical
    assert historical[closed]["lifecycle"] == "closed"

    # Explicit history visibility is still bounded to this organization.
    other_org = str(pg_conn.execute(
        "INSERT INTO orgs (name, is_pilot) VALUES ('UnrelatedOrg', true) RETURNING id"
    ).fetchone()["id"])
    foreign = _project(pg_conn, other_org, "Confidential Closed")
    pg_conn.execute("UPDATE projects SET status='closed' WHERE id=%s", (foreign,))
    assert foreign not in {p["project_id"] for p in list_projects(
        pg_conn, org_id, member_id, include_closed=True,
    )["projects"]}


def test_server_reads_freely_and_only_suggests_or_records():
    server = build_server(
        "00000000-0000-0000-0000-000000000000", "00000000-0000-0000-0000-000000000001", connect=lambda: None,
    )
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    reads = {"read_portfolio_sources", "calendar_invite_link", "get_decision_history", "get_source_health", "get_support_case", "open_ondatrace", "get_my_support_cases", "get_product_help", "get_attention_item", "get_project_status", "list_projects", "what_needs_attention", "get_fact_history", "list_host_evidence", "get_triage_status", "get_triage_targets", "list_portfolio_reviews", "get_portfolio_review", "get_latest_portfolio_review"}
    writes = {"submit_portfolio_findings", "add_support_case_detail", "create_support_case", "add_signal", "submit_host_evidence", "delete_host_evidence", "propose_change", "rate_item", "schedule_review", "create_project", "claim_triage_updates", "read_triage_chunk", "submit_triage_result", "prepare_portfolio_review"}
    # decide_proposal is the card's own button (visibility app, separate decide permission): tests/test_mcp_decide.py.
    assert set(tools) - {"decide_proposal", "request_date_check", "forecast_date", "prepare_followup_message", "send_followup_message", "schedule_followup_meeting", "record_jira_date_reply", "get_smartsheet_permissions"} == reads | writes
    assert all(tools[n].annotations.read_only_hint for n in reads)
    # The only destructive tool removes the caller's own private host note and nothing else.
    own_note_removal = "delete_host_evidence"
    assert all(not tools[n].annotations.read_only_hint for n in writes)
    assert {n for n in tools if tools[n].annotations.destructive_hint} == {own_note_removal}
    for name, tool in tools.items():
        annotations = tool.annotations
        assert annotations is not None, name
        assert annotations.open_world_hint is (name in {"send_followup_message","schedule_followup_meeting","get_smartsheet_permissions"}), name
        assert annotations.idempotent_hint is (name in reads or name in {"get_smartsheet_permissions", own_note_removal}), name
        assert tool.input_schema["type"] == "object", name
        assert tool.description, name
        assert tool.title == mcp_server.TOOL_TITLES[name] and len(name) <= 64, name
        assert annotations.title == tool.title, name   # the Claude directory reads annotations.title
    required = {
        "open_ondatrace": set(), "get_source_health": set(), "get_decision_history": set(), "what_needs_attention": set(), "list_projects": set(),
        "get_my_support_cases": set(), "get_product_help": set(), "get_triage_status": set(),
        "list_portfolio_reviews": set(), "get_attention_item": {"item_type","item_id"},
        "get_project_status": {"project"}, "get_fact_history": {"fact_key"},
        "get_support_case": {"case_id"}, "get_portfolio_review": {"review_id"},
        "get_latest_portfolio_review": {"series_id"}, "get_triage_targets": {"project_id"},
        "add_signal": {"text"}, "submit_host_evidence": {"project_id","host","provider","observation","request_id"},
        "list_host_evidence": set(), "delete_host_evidence": {"evidence_id"}, "rate_item": {"item_type","item_id","useful"},
        "propose_change": {"project","field","new_value","reason"},
        "schedule_review": {"item_type","item_id","review_on","reason"}, "create_project": {"name"},
        "prepare_followup_message": {"finding_id","connection_id","transport","destination","subject","body","request_id","expected_org_id","expected_user_id"},
        "send_followup_message": {"draft_id","expected_org_id","expected_user_id"},
        "record_jira_date_reply": {"finding_id","comparison","outcome","reason","request_id","expected_org_id","expected_user_id"},
        "calendar_invite_link": {"finding_id","provider","title","purpose","invitees","expected_org_id","expected_user_id"},
        "schedule_followup_meeting": {"finding_id","connection_id","title","agenda","start_at","duration","invitees","request_id","expected_org_id","expected_user_id"},
        "get_smartsheet_permissions": {"finding_id","expected_org_id","expected_user_id"},
        "forecast_date": {"project_id","mode","current_date","new_date","expected_org_id","expected_user_id"},
        "request_date_check": {"finding_id","recipient_id","review_on","question","request_id","expected_org_id","expected_user_id"},
        "decide_proposal": {"proposal_id","decision"},
        "create_support_case": {"summary","description","request_id"},
        "add_support_case_detail": {"case_id","body","request_id"},
        "prepare_portfolio_review": {"request_id","period_start","period_end"},
        "claim_triage_updates": {"request_id"},
        "read_triage_chunk": {"lease_id","source_revision","chunk_index"},
        "submit_triage_result": {"lease_id","request_id","source_revision","outcome","reason"},
        "read_portfolio_sources": set(),
        "submit_portfolio_findings": {"snapshot","request_id","report"},
    }
    assert set(required) == set(tools)
    for name, fields in required.items():
        assert set(tools[name].input_schema.get("required", [])) == fields, name
        assert fields <= set(tools[name].input_schema.get("properties", {})), name
        for field, schema in tools[name].input_schema.get("properties", {}).items():
            if field in ("proposals", "evidence_signal_ids"):
                assert {option["type"] for option in schema["anyOf"]} == {"array", "null"}, name
                item_type = "object" if field == "proposals" else "string"
                assert next(option for option in schema["anyOf"] if option["type"] == "array")["items"]["type"] == item_type, name
            else:
                expected = "object" if field == "report" else "boolean" if field in {"useful", "include_closed"} else "integer" if field in {"limit", "chunk_index", "duration"} else "string"
                assert schema["type"] == expected, (name, field)
    # Nothing an assistant can call approves, rejects or closes anything.
    assert not any(word in name for name in tools for word in ("approve", "accept", "reject", "close", "resolve"))
    assert not any("publish" in name for name in tools)


def test_member_lookup_requires_membership_in_the_org(pg_conn, org_id):
    user_id = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('Lead@Example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('outsider@example.com', 'x')")

    assert member_user_id(pg_conn, org_id, " lead@example.com ") == user_id
    assert member_user_id(pg_conn, org_id, "outsider@example.com") is None
    assert member_user_id(pg_conn, "not-an-id", "lead@example.com") is None


def test_attention_tools_leave_out_items_built_on_someone_elses_email(pg_conn, org_id):
    project_id = _project(pg_conn, org_id, "Board Launch")
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    other = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('other@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    for member in (owner, other):   # the MCP server only ever answers as a member of the org
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (member, org_id))
    connection_id = pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id",
        (owner,),
    ).fetchone()["id"]
    message_id = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, is_personal, owner_user_id) "
        "VALUES (%s, 'google_email', 'ceo@example.com', 'Board wants a new date.', 'ext-1', %s, true, %s) RETURNING id",
        (org_id, str(connection_id), owner),
    ).fetchone()["id"])
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-12-01", rationale="Email named a date.",
        evidence_refs=[{"source": "google_email", "message_id": message_id}],
    )

    def ids(viewer):
        return [i["item_id"] for i in what_needs_attention(pg_conn, org_id, viewer)["items"]]

    assert proposal_id in ids(owner) and proposal_id not in ids(other)
    assert "error" in get_attention_item(pg_conn, org_id, other, "proposal", proposal_id)
    detail = get_attention_item(pg_conn, org_id, owner, "proposal", proposal_id)
    assert detail["evidence"][0]["quoted_source_data"] == "Board wants a new date."
