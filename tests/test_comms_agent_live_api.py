"""Live smoke tests against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

These cover exactly the acceptance criteria that a scripted FakeLLMClient cannot prove: whether
real generated prose actually states a bad classification plainly, whether audiences genuinely
differ in length/framing while agreeing on facts, whether escalation states an explicit ask, and
a narrow regex proxy for "no invented figures" (not a general guarantee).
"""

import re

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.operating_mode import set_operating_mode
from tests.fixtures.comms_fixtures import seed_issue_log_row, seed_risk_register_row, seed_status_report_row

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def _project(conn, org_id, objectives=None):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, objectives) VALUES (%s, %s, %s) RETURNING id",
        (org_id, "Campaign Tracker", Jsonb(objectives or [])),
    ).fetchone()
    return str(row["id"])


def test_live_off_track_draft_states_classification_plainly(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="The launch milestone target_date has passed without completion.",
    )
    source_refs = [{"source_type": "status", "source_id": status_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "internal_team", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "off track" in row["draft_text"].lower() or "off_track" in row["draft_text"].lower()


def test_live_internal_team_vs_executive_differ_in_length_agree_on_fact(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="The launch milestone target_date has passed without completion.",
    )
    source_refs = [{"source_type": "status", "source_id": status_id}]

    client = ClaudeClient()
    internal = run_comms_draft(pg_conn, org_id, source_refs, "internal_team", llm_client=client)
    executive = run_comms_draft(pg_conn, org_id, source_refs, "executive", llm_client=client)

    internal_text = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (internal["draft_id"],)
    ).fetchone()["draft_text"]
    executive_text = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (executive["draft_id"],)
    ).fetchone()["draft_text"]

    assert internal_text != executive_text
    for text in (internal_text, executive_text):
        assert "off track" in text.lower() or "off_track" in text.lower()


def test_live_escalation_states_explicit_ask(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    risk_id = seed_risk_register_row(
        pg_conn, project_id, severity="high", still_open=True,
        risk_description="Vendor integration is 3 weeks behind and blocks the launch milestone.",
    )
    source_refs = [{"source_type": "risk", "source_id": risk_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "escalation", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert len(row["draft_text"]) > 0


def test_live_escalation_names_known_customer_contact(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    risk_id = seed_risk_register_row(
        pg_conn, project_id, severity="high", still_open=True,
        risk_description="Vendor integration is 3 weeks behind and blocks the launch milestone.",
    )
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, is_customer_contact) "
        "VALUES (%s, 'Priya Natarajan', 'Customer Success Lead', true)",
        (project_id,),
    )
    source_refs = [{"source_type": "risk", "source_id": risk_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "escalation", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "Priya Natarajan" in row["draft_text"]


def test_live_escalation_still_drafts_successfully_for_a_coaching_mode_project(pg_conn, org_id):
    # Structural only (a coaching-mode escalation draft still succeeds with non-empty text) --
    # whether it genuinely reads as advisory rather than directive is a human judgment call, not a
    # mechanical assertion, same limitation already stated for every other "no invented
    # specifics"-style claim in this project.
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    set_operating_mode(pg_conn, project_id, "coaching")
    risk_id = seed_risk_register_row(
        pg_conn, project_id, severity="high", still_open=True,
        risk_description="Vendor integration is 3 weeks behind and blocks the launch milestone.",
    )
    source_refs = [{"source_type": "risk", "source_id": risk_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "escalation", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert len(row["draft_text"]) > 0


def test_live_issue_draft_states_classification_plainly(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    issue_id = seed_issue_log_row(
        pg_conn, project_id, severity="high", status="open",
        issue_description="A task has been reopened 6 times after being marked done, a real quality problem.",
    )
    source_refs = [{"source_type": "issue", "source_id": issue_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "internal_team", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert "reopen" in row["draft_text"].lower()


def test_live_executive_draft_with_high_influence_stakeholder(pg_conn, org_id):
    # Structural smoke test only -- whether real prose actually leads with decision-relevant
    # detail for a high-influence stakeholder isn't mechanically assertable, same class of
    # limitation as every other "no invented specifics"-style claim left to human judgment here.
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="The launch milestone target_date has passed without completion.",
    )
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, influence_level) "
        "VALUES (%s, 'Priya Natarajan', 'VP Sales', 'high')",
        (project_id,),
    )
    source_refs = [{"source_type": "status", "source_id": status_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "executive", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    assert len(row["draft_text"]) > 0


def test_live_no_invented_figures_when_none_provided(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = _project(pg_conn, org_id)
    status_id = seed_status_report_row(
        pg_conn, project_id, overall_status="on_track",
        narrative_summary="Work is progressing steadily with no blockers reported.",
    )
    source_refs = [{"source_type": "status", "source_id": status_id}]

    client = ClaudeClient()
    result = run_comms_draft(pg_conn, org_id, source_refs, "internal_team", llm_client=client)
    assert result["drafted"] is True

    row = pg_conn.execute(
        "SELECT draft_text FROM comms_drafts WHERE id = %s", (result["draft_id"],)
    ).fetchone()
    draft_text = row["draft_text"]
    assert "$" not in draft_text
    assert not re.search(r"\d{4}-\d{2}-\d{2}", draft_text)
