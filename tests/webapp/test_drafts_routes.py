from tests.fixtures.comms_fixtures import seed_comms_draft, seed_risk_register_row, seed_status_report_row
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


def test_draft_detail_breadcrumb_for_project_scoped_draft(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Breadcrumb Draft Project")
    draft_id = seed_comms_draft(pg_conn, project_id=project_id)

    resp = client.get(f"/orgs/{org_id}/drafts/{draft_id}")
    assert resp.status_code == 200
    assert '<nav class="breadcrumbs" aria-label="Breadcrumb">' in resp.text
    assert f'<a href="/orgs/{org_id}/projects">Projects</a>' in resp.text
    assert f'<a href="/orgs/{org_id}/projects/{project_id}">Breadcrumb Draft Project</a>' in resp.text
    assert f'<a href="/orgs/{org_id}/projects/{project_id}/reports">Reports &amp; Comms</a>' in resp.text
    assert '<li aria-current="page">Draft</li>' in resp.text
    assert "&larr; back to" not in resp.text


def test_draft_detail_breadcrumb_for_org_level_draft(client, pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    resp = client.get(f"/orgs/{org_id}/drafts/{draft_id}")
    assert resp.status_code == 200
    assert f'<a href="/orgs/{org_id}/portfolio/reports">Portfolio Reports</a>' in resp.text
    assert '<li aria-current="page">Draft</li>' in resp.text
    assert "&larr; back to" not in resp.text


def test_approve_then_reject_fails(client, pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    approve_resp = client.post(f"/orgs/{org_id}/drafts/{draft_id}/approve")
    assert approve_resp.status_code == 200  # followed the redirect back to the detail page

    reject_resp = client.post(f"/orgs/{org_id}/drafts/{draft_id}/reject", data={"reason": "too late"})
    assert reject_resp.status_code == 200
    assert "already approved" in reject_resp.text

    row = pg_conn.execute("SELECT approval_status FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row["approval_status"] == "approved"  # never silently flipped


def test_edit_succeeds_while_draft_fails_once_approved(client, pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="original text")

    edit_resp = client.post(f"/orgs/{org_id}/drafts/{draft_id}/edit", data={"draft_text": "edited text"})
    assert edit_resp.status_code == 200
    row = pg_conn.execute("SELECT draft_text FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row["draft_text"] == "edited text"

    client.post(f"/orgs/{org_id}/drafts/{draft_id}/approve")

    second_edit_resp = client.post(f"/orgs/{org_id}/drafts/{draft_id}/edit", data={"draft_text": "too late edit"})
    assert "no longer editable" in second_edit_resp.text
    row_2 = pg_conn.execute("SELECT draft_text FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row_2["draft_text"] == "edited text"  # unchanged by the rejected edit attempt


def test_send_requires_approved_status(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, approval_status="draft")

    resp = client.post(
        f"/orgs/{org_id}/drafts/{draft_id}/send", data={"org_connector_id": connector_id, "channel": ""}
    )
    assert resp.status_code == 200
    assert "must be &#39;approved&#39;" in resp.text or "must be 'approved'" in resp.text

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_deliveries WHERE draft_id = %s", (draft_id,)
    ).fetchone()["n"]
    assert count == 0


def test_send_requires_a_connector_of_category_comms(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    ppm_connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, approval_status="approved")

    resp = client.post(
        f"/orgs/{org_id}/drafts/{draft_id}/send", data={"org_connector_id": ppm_connector_id, "channel": ""}
    )
    assert resp.status_code == 200

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_deliveries WHERE draft_id = %s", (draft_id,)
    ).fetchone()["n"]
    assert count == 0


def test_send_succeeds_with_approved_draft_and_comms_connector(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, approval_status="approved")

    resp = client.post(
        f"/orgs/{org_id}/drafts/{draft_id}/send", data={"org_connector_id": connector_id, "channel": "#demo"}
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT delivery_status, channel FROM comms_deliveries WHERE draft_id = %s", (draft_id,)
    ).fetchone()
    assert row["delivery_status"] == "sent"
    assert row["channel"] == "#demo"


def test_draft_detail_page_shows_type_urgency_copy_button_and_no_bare_review_heading(client, pg_conn, org_id):
    """Covers 4 of the user's own Portfolio-comms feedback points at once: a Comms Type/Urgency
    reading on the draft itself, a real copy-to-clipboard control next to the draft text, the
    vague "Review" heading dropped in favor of "Approve or reject", and "Send via my email"
    appearing before (not after) the Approve/Reject section in the page's own source order."""
    draft_id = seed_comms_draft(pg_conn, org_id=org_id, draft_text="Body text")

    resp = client.get(f"/orgs/{org_id}/drafts/{draft_id}")
    assert resp.status_code == 200
    assert "Comms Type: General Update" in resp.text
    assert "Urgency:" in resp.text
    assert '<h2>Review</h2>' not in resp.text
    assert "Approve or reject" in resp.text
    assert 'data-copy-target="draft-text-area"' in resp.text
    assert 'id="draft-text-area"' in resp.text

    send_email_pos = resp.text.index("Send via my email")
    approve_reject_pos = resp.text.index("Approve or reject")
    assert send_email_pos < approve_reject_pos


def test_draft_detail_source_data_reads_as_plain_english_not_raw_field_dumps(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track", narrative_summary="Vendor delay")
    draft_id = seed_comms_draft(
        pg_conn, project_id=project_id, source_refs=[{"source_type": "status", "source_id": status_id}],
    )

    resp = client.get(f"/orgs/{org_id}/drafts/{draft_id}")
    assert resp.status_code == 200
    assert "Vendor delay" in resp.text
    assert "Off Track" in resp.text
    # The old raw dump ("overall_status=off_track") is gone, replaced by real prose.
    assert "overall_status=" not in resp.text


def test_portfolio_reports_list_filters_by_approval_status(client, pg_conn, org_id):
    # These are org-level drafts (no project_id) -- reviewed on the portfolio-level Reports & Comms
    # page now, not a org-wide drafts list (removed; project-scoped and portfolio-scoped pages
    # between them cover every draft, since every draft has either a project_id or is org-level).
    draft_seed = seed_comms_draft(pg_conn, org_id=org_id, approval_status="draft", draft_text="draft one")
    approved_seed = seed_comms_draft(pg_conn, org_id=org_id, approval_status="approved", draft_text="approved one")
    rejected_seed = seed_comms_draft(pg_conn, org_id=org_id, approval_status="rejected", draft_text="rejected one")

    resp = client.get(f"/orgs/{org_id}/portfolio/reports", params={"approval_status": "rejected"})
    assert resp.status_code == 200
    assert "rejected one" in resp.text
    assert "draft one" not in resp.text
    assert "approved one" not in resp.text


def test_portfolio_reports_list_shows_comms_type_and_urgency_and_audience_help(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track")
    seed_comms_draft(
        pg_conn, org_id=org_id, draft_text="An update",
        source_refs=[{"source_type": "status", "source_id": status_id}],
    )

    resp = client.get(f"/orgs/{org_id}/portfolio/reports")
    assert resp.status_code == 200
    assert "Comms Type" in resp.text
    assert "Status Update" in resp.text
    assert "Urgency" in resp.text
    assert "badge-high" in resp.text
    assert "What's different between these audiences?" in resp.text
    assert "leads with the single most important implication" in resp.text  # executive's own description


def test_project_reports_list_shows_comms_type_and_urgency_and_audience_help(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="medium", still_open=True)
    seed_comms_draft(
        pg_conn, project_id=project_id, draft_text="A risk update",
        source_refs=[{"source_type": "risk", "source_id": risk_id}],
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/reports")
    assert resp.status_code == 200
    assert "Comms Type" in resp.text
    assert "Risk Alert" in resp.text
    assert "badge-medium" in resp.text
    assert "What's different between these audiences?" in resp.text


def test_reject_is_idempotent(client, pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    first = client.post(f"/orgs/{org_id}/drafts/{draft_id}/reject", data={"reason": "bad"})
    assert first.status_code == 200

    second = client.post(f"/orgs/{org_id}/drafts/{draft_id}/reject", data={"reason": "bad again"})
    assert second.status_code == 200
    assert "already approved" not in second.text  # idempotent no-op, not an error path

    row = pg_conn.execute(
        "SELECT approval_status, rejected_reason FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert row["approval_status"] == "rejected"
    assert row["rejected_reason"] == "bad"  # first reason wins, second call was a no-op


def test_send_via_email_requires_a_connected_account(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    draft_id = seed_comms_draft(pg_conn, project_id=project_id, approval_status="approved")

    resp = client.get(f"/orgs/{org_id}/drafts/{draft_id}")
    assert "No personal email account connected." in resp.text


def test_send_via_email_requires_approved_status(client, pg_conn, org_id, test_user):
    from pmo_agents.email_sync.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "P1")
    draft_id = seed_comms_draft(pg_conn, project_id=project_id, approval_status="draft")

    resp = client.post(
        f"/orgs/{org_id}/drafts/{draft_id}/send-email",
        data={"connection_id": connection_id, "to_address": "recipient@example.com"},
    )
    assert resp.status_code == 200
    assert "must be &#39;approved&#39;" in resp.text or "must be 'approved'" in resp.text

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_deliveries WHERE draft_id = %s", (draft_id,)
    ).fetchone()["n"]
    assert count == 0


def test_send_via_email_succeeds_with_approved_draft_and_connected_account(
    client, pg_conn, org_id, test_user, fake_email_client,
):
    from pmo_agents.email_sync.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "P1")
    draft_id = seed_comms_draft(
        pg_conn, project_id=project_id, audience="internal_team", draft_text="Status update.",
        approval_status="approved",
    )

    resp = client.post(
        f"/orgs/{org_id}/drafts/{draft_id}/send-email",
        data={"connection_id": connection_id, "to_address": "recipient@example.com"},
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT delivery_status, channel, org_connector_id, connector_type FROM comms_deliveries WHERE draft_id = %s",
        (draft_id,),
    ).fetchone()
    assert row["delivery_status"] == "sent"
    assert row["channel"] == "recipient@example.com"
    assert row["org_connector_id"] is None
    assert row["connector_type"] == "google_email"
    assert fake_email_client.sent_messages[0]["subject"] == "pmo-agents update -- internal team"
