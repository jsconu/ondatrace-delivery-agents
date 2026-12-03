"""Confirming a discovered project reads the signals it came from and puts what they establish on
Today in plain language; a model failure never blocks the confirm and leaves a way to retry."""

import pytest

from pmo_agents.entitlements import grant_entitlement
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from webapp.deps import get_llm_client
from webapp.main import app

EMAIL = ("Quick heads-up on the billing cutover: the vendor still hasn't sent the new billing schema. "
         "If we don't have it by Oct 10 we can't hit the Nov 1 go-live.")


@pytest.fixture()
def draft_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    project_id = seed_project(pg_conn, org_id, "Ledger Move", status="draft")
    message_id = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'email', 'Dana Reyes', %s) RETURNING id",
        (org_id, EMAIL),
    ).fetchone()["id"]
    pg_conn.execute(
        "INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (project_id, message_id),
    )
    return project_id


@pytest.fixture()
def llm():
    holder = {}
    app.dependency_overrides[get_llm_client] = lambda: holder["client"]
    yield holder
    del app.dependency_overrides[get_llm_client]


def _confirm(client, org_id, project_id):
    return client.post(
        f"/orgs/{org_id}/projects/{project_id}/confirm-discovery",
        data={"project_name": "Ledger Move"}, follow_redirects=False,
    )


def test_confirming_proposes_what_the_signals_establish_and_today_shows_it_plainly(client, pg_conn, org_id, draft_project, llm):
    llm["client"] = FakeLLMClient([
        tool_call_result([("c1", "flag_risk", {
            "description": "Nov 1 go-live at risk: vendor billing schema not delivered.", "severity": "high",
            "excerpt": "we can't hit the Nov 1 go-live",
        })]),
        text_result("Done."),
    ])

    resp = _confirm(client, org_id, draft_project)

    assert resp.status_code == 303 and resp.headers["location"].endswith("?confirmed=1&proposals=1")
    page = client.get(resp.headers["location"]).text
    assert "proposed 1\n        change" in page and "Review them on Today" in page
    # A per-source suggestion is reviewed on its project's page; portfolio reasoning decides Today.
    today = client.get(f"/orgs/{org_id}/projects/{draft_project}").text
    assert "New risk (high): Nov 1 go-live at risk" in today
    assert "we can&#39;t hit the Nov 1 go-live" in today and "Dana Reyes (email)" in today


def test_a_model_failure_still_confirms_and_offers_a_retry(client, pg_conn, org_id, draft_project, llm):
    llm["client"] = FakeLLMClient([])  # raises on the first call, like an outage

    resp = _confirm(client, org_id, draft_project)

    assert resp.headers["location"].endswith("?confirmed=1&proposals=failed")
    assert pg_conn.execute("SELECT status FROM projects WHERE id = %s", (draft_project,)).fetchone()["status"] == "finalized"
    page = client.get(resp.headers["location"]).text
    assert "couldn't read its source signals just now" in page and "Read source signals" in page

    llm["client"] = FakeLLMClient([text_result("Nothing to propose.")])
    retry = client.post(f"/orgs/{org_id}/projects/{draft_project}/evidence/read", follow_redirects=False)

    assert retry.headers["location"].endswith("?proposals=0")
    page = client.get(retry.headers["location"]).text
    assert "found nothing to propose yet" in page and "Read source signals" not in page



def test_project_page_does_not_leak_private_source_or_risk_to_other_member(
    member_client, pg_conn, org_id, test_user,
):
    grant_entitlement(pg_conn, org_id, "project_signals")
    project_id = seed_project(pg_conn, org_id, "Private Launch", status="finalized")
    message_id = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, author, body, source_url, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'Owner',
                   'Private Smartsheet row: SSO cutover is at risk.',
                   'https://app.smartsheet.com/sheets/private?rowId=7',
                   true, %s)
           RETURNING id""",
        (org_id, test_user["id"]),
    ).fetchone()["id"])
    pg_conn.execute(
        """INSERT INTO project_evidence_links
           (project_id, inbox_message_id, link_type, confidence)
           VALUES (%s, %s, 'discovery', .9)""",
        (project_id, message_id),
    )
    pg_conn.execute(
        """INSERT INTO risk_register
           (project_id, risk_key, risk_description, category, severity, evidence,
            first_detected_date, still_open, lifecycle_status, last_observed_at)
           VALUES (%s, 'proposal:private-test',
                   'Private customer launch risk from the Smartsheet row.',
                   'reported', 'high', %s::jsonb,
                   CURRENT_DATE, true, 'active', now())""",
        (
            project_id,
            __import__("json").dumps([
                {
                    "type": "source_signal",
                    "inbox_message_id": message_id,
                    "source": "smartsheet_signal",
                    "excerpt": "SSO cutover is at risk.",
                }
            ]),
        ),
    )

    stored = pg_conn.execute(
        "SELECT risk_description, evidence FROM risk_register WHERE project_id = %s AND risk_key = 'proposal:private-test'",
        (project_id,),
    ).fetchone()
    assert stored is not None
    assert stored["risk_description"] == "Private customer launch risk from the Smartsheet row."
    assert stored["evidence"][0]["inbox_message_id"] == message_id

    outsider = member_client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert outsider.status_code == 200
    assert "Private Smartsheet row: SSO cutover is at risk." not in outsider.text
    assert "Private customer launch risk from the Smartsheet row." not in outsider.text
    assert "https://app.smartsheet.com/sheets/private?rowId=7" not in outsider.text
    assert "source signal linked to this project" not in outsider.text

    read = member_client.post(
        f"/orgs/{org_id}/projects/{project_id}/evidence/read",
        follow_redirects=False,
    )
    assert read.status_code == 303
    assert read.headers["location"].endswith("?proposals=0")
    assert pg_conn.execute(
        "SELECT extracted_at FROM project_evidence_links WHERE project_id = %s AND inbox_message_id = %s",
        (project_id, message_id),
    ).fetchone()["extracted_at"] is None
