from datetime import datetime, timezone

from pmo_agents.connectors.base import ExternalComm
from pmo_agents.connectors.tools import insert_inbox_message_from_external
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project


def _conflict(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Customer Launch", status="finalized")
    message_id = str(
        pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body) "
            "VALUES (%s, 'outlook_email', 'vp@example.com', 'Move launch to 2026-10-19.') RETURNING id",
            (org_id,),
        ).fetchone()["id"]
    )
    for value, refs in (
        ("2026-10-19", [{"source": "outlook_email", "message_id": message_id}]),
        ("2026-10-12", [{"source": "meeting_transcript"}]),
    ):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value,
            rationale="Source named a date.", evidence_refs=refs,
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    return str(
        pg_conn.execute(
            "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
            (org_id,),
        ).fetchone()["id"]
    )


def test_today_card_links_to_the_item_detail(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert f"/orgs/{org_id}/today/items/finding/{finding_id}" in resp.text
    assert "Conflicting target completion date for Customer Launch" in resp.text


def test_item_detail_puts_next_steps_before_the_evidence(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    resp = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")
    assert resp.status_code == 200
    text = resp.text
    assert text.index("Suggested next steps") < text.index("The evidence") < text.index("How these were connected")
    # Ways to act (message, meeting) come after what to do, and before the evidence.
    assert text.index("Suggested next steps") < text.index("Set up a meeting") < text.index("The evidence")
    assert "Move launch to 2026-10-19." in text
    assert f"/orgs/{org_id}/attention/findings/{finding_id}/status" in text


def test_today_transition_is_progressive_and_keeps_native_detail_links(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    today = client.get(f"/orgs/{org_id}/today").text
    detail = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}").text
    assert f'data-today-card="finding-{finding_id}"' in today
    assert f'data-today-detail="finding-{finding_id}"' in detail
    assert f'href="/orgs/{org_id}/today/items/finding/{finding_id}"' in today
    assert "@view-transition { navigation: auto; }" in today
    assert "@view-transition { navigation: auto; }" in detail
    # The animation itself is shared CSS; reduced motion gets neither a named header nor a named card.
    assert "prefers-reduced-motion: no-preference" in detail
    assert "(prefers-reduced-motion: reduce)').matches" in today
    css = client.get("/static/style.css").text
    assert "::view-transition-group(today-selected-card)" in css
    assert css.index("Today card zoom") < css.index("::view-transition-group(today-selected-card)")
    assert "today-zoom-ready" in today and 'rel="expect"' not in today
    returning = client.get(f"/orgs/{org_id}/today?zoom=finding-{finding_id}").text
    assert '<link rel="expect" href="#today-zoom-ready" blocking="render">' in returning
    # A navigation animation must not replace an authorization-checked detail URL.
    assert "Suggested next steps" in detail
    assert f'href="/orgs/{org_id}/today?zoom=finding-{finding_id}"' in detail
    assert "titleLink.click()" in today
    assert "selectedOnReturn" in today


def test_item_detail_404s_for_another_orgs_item(client, pg_conn, org_id):
    other_org = str(
        pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Other', true) RETURNING id").fetchone()["id"]
    )
    foreign_finding = _conflict(pg_conn, other_org)
    resp = client.get(f"/orgs/{org_id}/today/items/finding/{foreign_finding}")
    assert resp.status_code == 404


def test_item_detail_404s_for_bad_type_or_id(client, org_id):
    assert client.get(f"/orgs/{org_id}/today/items/bogus/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.get(f"/orgs/{org_id}/today/items/finding/not-a-uuid").status_code == 404
    assert client.get(f"/orgs/{org_id}/today/items/finding/00000000-0000-0000-0000-000000000000").status_code == 404


def test_reviewed_finding_shows_as_reference_without_actions(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    pg_conn.execute("UPDATE portfolio_findings SET status = 'acknowledged' WHERE id = %s", (finding_id,))
    resp = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")
    assert resp.status_code == 200
    assert "already been acknowledged" in resp.text
    assert f"/attention/findings/{finding_id}/status" not in resp.text


def test_today_and_detail_carry_the_people_side_and_a_coaching_tip(client, pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "coaching")
    finding_id = _conflict(pg_conn, org_id)

    today = client.get(f"/orgs/{org_id}/today").text
    assert 'class="guide-bar"' in today and "People side" in today and "See the full tip on Coaching" in today

    detail = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}").text
    assert "The people side" in detail and "Coaching tip" in detail
    assert f'href="/orgs/{org_id}/coaching"' in detail


def test_marking_a_finding_not_important_says_what_was_removed_and_can_be_undone(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)

    resp = client.post(f"/orgs/{org_id}/attention/findings/{finding_id}/status", data={"status": "dismissed"}, follow_redirects=False)
    assert resp.headers["location"] == f"/orgs/{org_id}/today?removed={finding_id}"
    today = client.get(resp.headers["location"]).text
    assert "Conflicting target completion date for Customer Launch&rdquo;</strong> removed because you marked it not important." in today
    assert f"/today/items/finding/{finding_id}" not in today   # gone from the list

    client.post(f"/orgs/{org_id}/attention/findings/{finding_id}/reopen")
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (finding_id,)).fetchone()["status"] == "open"
    assert f"/today/items/finding/{finding_id}" in client.get(f"/orgs/{org_id}/today").text


def test_removed_notice_never_shows_an_open_finding(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    assert "removed because" not in client.get(f"/orgs/{org_id}/today?removed={finding_id}").text
    resp = client.post(f"/orgs/{org_id}/attention/findings/{finding_id}/reopen", follow_redirects=False)
    assert resp.status_code == 404 or "error=" in resp.headers.get("location", "")


def _someone_elses_email(pg_conn, org_id, body):
    """A message pulled from another member's connected mailbox: the signed-in user can't read it."""
    owner_id = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('mailbox-owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"]
    # The owner can legitimately supply evidence to this org, but the signed-in member still
    # cannot read that owner's personal mailbox or any finding derived from it.
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (owner_id, org_id))
    connection_id = pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id",
        (owner_id,),
    ).fetchone()["id"]
    return str(
        pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, is_personal, owner_user_id) "
            "VALUES (%s, 'google_email', 'ceo@example.com', %s, 'ext-9', %s, true, %s) RETURNING id",
            (org_id, body, str(connection_id), owner_id),
        ).fetchone()["id"]
    )


def _hidden_conflict(pg_conn, org_id):
    """A contradiction whose one side rests on someone else's email."""
    project_id = seed_project(pg_conn, org_id, "Board Launch", status="finalized")
    message_id = _someone_elses_email(pg_conn, org_id, "Move launch to 2026-10-19.")
    proposals = [
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value,
            rationale="Source named a date.", evidence_refs=refs,
        )
        for value, refs in (
            ("2026-10-19", [{"source": "google_email", "message_id": message_id}]),
            ("2026-10-12", [{"source": "meeting_transcript"}]),
        )
    ]
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    finding_id = str(
        pg_conn.execute(
            "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'", (org_id,),
        ).fetchone()["id"]
    )
    return project_id, finding_id, proposals


def test_hidden_conflict_cannot_be_settled_by_posting_its_id(client, pg_conn, org_id):
    _, finding_id, proposals = _hidden_conflict(pg_conn, org_id)

    resp = client.post(
        f"/orgs/{org_id}/attention/findings/{finding_id}/choose", data={"proposal_id": proposals[1]},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert "isn%27t%20available" in resp.headers["location"] or "isn't available" in resp.headers["location"]
    statuses = pg_conn.execute(
        "SELECT status FROM state_change_proposals WHERE id = ANY(%s::uuid[])", (proposals,),
    ).fetchall()
    assert {r["status"] for r in statuses} == {"open"}


def test_project_page_leaves_out_items_the_viewer_cant_see(client, pg_conn, org_id):
    project_id, finding_id, _ = _hidden_conflict(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")

    assert resp.status_code == 200
    assert f"/today/items/finding/{finding_id}" not in resp.text


def test_item_built_on_someone_elses_email_is_hidden_from_the_signed_in_user(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Board Launch", status="finalized")
    message_id = _someone_elses_email(pg_conn, org_id, "Board wants a new date.")
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-12-01", rationale="Email named a date.",
        evidence_refs=[{"source": "google_email", "message_id": message_id}],
    )

    page = client.get(f"/orgs/{org_id}/today/items/proposal/{proposal_id}")
    assert page.status_code == 404
    assert "This item isn" in page.text and "Board wants" not in page.text
    assert f"/today/items/proposal/{proposal_id}" not in client.get(f"/orgs/{org_id}/today").text
    resp = client.post(
        f"/orgs/{org_id}/attention/proposals/{proposal_id}/review", data={"status": "rejected"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "/today?error=" in resp.headers["location"]
    status = pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal_id,)).fetchone()
    assert status["status"] == "open"



def test_undo_and_the_removed_notice_follow_the_visibility_rule(client, pg_conn, org_id):
    """A finding resting on someone else's personal email is hidden from this member: its headline
    can't be read through ?removed=, and it can't be reopened by id."""
    project_id = seed_project(pg_conn, org_id, "Board Launch", status="finalized")
    owner_id = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('mailbox-owner2@example.com', 'x') RETURNING id"
    ).fetchone()["id"]
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (owner_id, org_id))
    personal = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'google_email', 'ceo@example.com', 'Board wants the 19th.', true, %s) RETURNING id",
        (org_id, owner_id),
    ).fetchone()["id"]
    shared = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'chat', 'Sam', 'Still the 12th.') RETURNING id",
        (org_id,),
    ).fetchone()["id"]
    for value, message_id in (("2026-10-19", personal), ("2026-10-12", shared)):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="Named a date.",
            evidence_refs=[{"source": "x", "message_id": str(message_id)}],
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    finding_id = str(pg_conn.execute(
        "UPDATE portfolio_findings SET status = 'dismissed' WHERE org_id = %s AND finding_type = 'contradiction' RETURNING id",
        (org_id,),
    ).fetchone()["id"])

    assert "removed because" not in client.get(f"/orgs/{org_id}/today?removed={finding_id}").text
    client.post(f"/orgs/{org_id}/attention/findings/{finding_id}/reopen")
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (finding_id,)).fetchone()["status"] == "dismissed"


def test_something_wrong_report_reaches_the_admin_list(client, pg_conn, org_id):
    finding_id = _conflict(pg_conn, org_id)
    page = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")
    assert "Something wrong with this?" in page.text

    resp = client.post(
        f"/orgs/{org_id}/attention/finding/{finding_id}/feedback",
        data={"reason": "wrong", "note": "The meeting moved the date back again."}, follow_redirects=False,
    )

    assert resp.status_code == 303 and resp.headers["location"].endswith("?reported=1#report")
    row = pg_conn.execute("SELECT reason, note, headline, status FROM result_feedback WHERE item_id = %s", (finding_id,)).fetchone()
    assert (row["reason"], row["note"], row["status"]) == ("wrong", "The meeting moved the date back again.", "new")
    assert row["headline"] == "Conflicting target completion date for Customer Launch"
    assert "Thanks. Your report went" in client.get(resp.headers["location"]).text


def test_cannot_report_an_item_you_cannot_see(client, pg_conn, org_id):
    _, finding_id, _ = _hidden_conflict(pg_conn, org_id)
    resp = client.post(
        f"/orgs/{org_id}/attention/finding/{finding_id}/feedback", data={"reason": "wrong"}, follow_redirects=False,
    )
    assert resp.status_code == 303 and "available" in resp.headers["location"]
    assert pg_conn.execute("SELECT count(*) AS n FROM result_feedback").fetchone()["n"] == 0



def test_three_source_conflict_choice_accepts_one_and_rejects_all_others(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Three-way Launch", status="finalized")
    proposals = []
    values = ("2026-10-10", "2026-10-11", "2026-10-12")
    for index, value in enumerate(values):
        message_id = str(pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body) "
            "VALUES (%s, 'chat', %s, %s) RETURNING id",
            (org_id, f"source-{index}", f"Launch is {value}."),
        ).fetchone()["id"])
        proposals.append(create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value,
            rationale="Source named a date.",
            evidence_refs=[{"source": "chat", "message_id": message_id}],
        ))

    assert detect_proposal_contradictions(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    finding_id = str(pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()["id"])

    page = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")
    assert page.status_code == 200
    assert all(value in page.text for value in values)

    response = client.post(
        f"/orgs/{org_id}/attention/findings/{finding_id}/choose",
        data={"proposal_id": proposals[1]},
        follow_redirects=False,
    )
    assert response.status_code == 303

    statuses = {
        str(row["id"]): row["status"]
        for row in pg_conn.execute(
            "SELECT id, status FROM state_change_proposals WHERE id = ANY(%s::uuid[])",
            (proposals,),
        ).fetchall()
    }
    assert statuses[proposals[1]] == "accepted"
    assert statuses[proposals[0]] == "rejected"
    assert statuses[proposals[2]] == "rejected"
    assert pg_conn.execute(
        "SELECT status FROM portfolio_findings WHERE id = %s", (finding_id,)
    ).fetchone()["status"] == "resolved"
    contradiction = pg_conn.execute(
        "SELECT status, claim_set FROM contradiction_records WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    assert contradiction["status"] == "resolved"
    assert len(contradiction["claim_set"]) == 3


def test_native_ingestion_provenance_reaches_today_detail_with_exact_excerpt_and_source_link(
    client, pg_conn, org_id
):
    """The reviewer sees the same provider-native source identity captured during ingestion."""
    source_url = 'https://outlook.office.com/mail/deeplink/read/message-123'
    body = 'Context before. Delivery is October 20, 2026. Context after.'
    message_id = insert_inbox_message_from_external(
        pg_conn,
        org_id,
        'outlook-connection-test',
        'outlook_email',
        ExternalComm('message-123', 'Program owner', body, datetime.now(timezone.utc), source_url=source_url),
    )
    project_id = seed_project(pg_conn, org_id, 'Provenance Launch', status='finalized')
    proposal_id = create_state_change_proposal(
        pg_conn,
        org_id=org_id,
        project_id=project_id,
        target_type='project',
        field_name='target_completion_date',
        proposed_value='2026-10-20',
        rationale='The source names the delivery date.',
        evidence_refs=[{
            'source': 'outlook_email',
            'message_id': message_id,
            'excerpt': 'Delivery is October 20, 2026.',
        }],
    )

    detail = client.get(f'/orgs/{org_id}/today/items/proposal/{proposal_id}')
    assert detail.status_code == 200
    assert 'Delivery is October 20, 2026.' in detail.text
    assert 'Context before.' in detail.text
    assert f'href="{source_url}"' in detail.text
    assert '>Open source<' in detail.text


def test_today_shows_a_generic_notice_when_a_suggestion_loses_its_source(client, pg_conn, org_id):
    from pmo_agents.portfolio_intelligence import source_rechecks

    project_id = seed_project(pg_conn, org_id, "Customer Launch", status="finalized")
    message_id = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) "
        "VALUES (%s, 'slack', 'vp@example.com', 'Launch slips to 2026-10-19.') RETURNING id", (org_id,),
    ).fetchone()["id"])
    create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="issue", field_name="create",
        proposed_value={"description": "Launch slips to 2026-10-19.", "severity": "high"},
        rationale="Launch slips to 2026-10-19.", inbox_message_id=message_id,
        evidence_refs=[{"inbox_message_id": message_id, "excerpt": "Launch slips to 2026-10-19."}],
    )
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = %s", (message_id,))
    source_rechecks.refresh(pg_conn, org_id)
    finding_id = str(pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'source_recheck'", (org_id,),
    ).fetchone()["id"])

    today = client.get(f"/orgs/{org_id}/today").text
    detail = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}").text

    assert "Needs recheck" in today and source_rechecks.HEADLINE in today and "Customer Launch" in today
    assert source_rechecks.HEADLINE in detail
    assert "2026-10-19" not in today and "2026-10-19" not in detail
