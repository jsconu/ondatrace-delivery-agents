"""Settling a contradiction from its Today item page by choosing one source's value, the project
page's own "Needs attention" list, and the left menu's open-item count."""

import json

from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project


def _message(pg_conn, org_id, source, author, body):
    return str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, occurred_at) "
        "VALUES (%s, %s, %s, %s, now()) RETURNING id",
        (org_id, source, author, body),
    ).fetchone()["id"])


def _contradiction(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Customer Launch")
    email = _message(pg_conn, org_id, "outlook_email", "sponsor@example.com", "Launch moves to Oct 20.")
    meeting = _message(pg_conn, org_id, "meeting_transcript", "Readiness meeting", "Still planning Oct 13.")
    later = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-20", rationale="Sponsor moved it.",
        evidence_refs=[{"source": "outlook_email", "message_id": email}],
    )
    earlier = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-13", rationale="Team still plans it.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": meeting}],
    )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    finding_id = str(pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'", (org_id,),
    ).fetchone()["id"])
    return finding_id, later, earlier


def test_today_links_a_finding_to_its_detail_page(client, pg_conn, org_id):
    finding_id, _, _ = _contradiction(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/today")

    assert f'/orgs/{org_id}/today/items/finding/{finding_id}"' in resp.text
    assert "Review finding" in resp.text


def test_item_page_offers_each_competing_value(client, pg_conn, org_id):
    finding_id, later, earlier = _contradiction(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")

    assert resp.status_code == 200
    assert "Use Oct 20, 2026" in resp.text and "Use Oct 13, 2026" in resp.text
    assert f'action="/orgs/{org_id}/attention/findings/{finding_id}/choose"' in resp.text
    assert f'value="{later}"' in resp.text and f'value="{earlier}"' in resp.text


def test_choosing_a_value_accepts_it_rejects_the_other_and_closes_the_finding(client, pg_conn, org_id):
    finding_id, later, earlier = _contradiction(pg_conn, org_id)

    resp = client.post(
        f"/orgs/{org_id}/attention/findings/{finding_id}/choose", data={"proposal_id": later},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    statuses = {
        str(r["id"]): r["status"] for r in pg_conn.execute(
            "SELECT id, status FROM state_change_proposals WHERE id = ANY(%s::uuid[])", ([later, earlier],),
        ).fetchall()
    }
    assert statuses == {later: "accepted", earlier: "rejected"}
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (finding_id,)).fetchone()["status"] == "resolved"
    assert pg_conn.execute(
        "SELECT status FROM contradiction_records WHERE org_id = %s", (org_id,),
    ).fetchone()["status"] == "resolved"
    assert "Customer Launch has two target dates" not in client.get(f"/orgs/{org_id}/today").text


def test_choosing_a_proposal_that_is_not_one_of_the_claims_is_refused(client, pg_conn, org_id):
    finding_id, _, _ = _contradiction(pg_conn, org_id)
    unrelated = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=seed_project(pg_conn, org_id, "Elsewhere"), target_type="project",
        field_name="target_completion_date", proposed_value="2026-12-01", rationale="x", evidence_refs=[],
    )

    resp = client.post(
        f"/orgs/{org_id}/attention/findings/{finding_id}/choose", data={"proposal_id": unrelated},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (finding_id,)).fetchone()["status"] == "open"


def test_left_menu_counts_every_open_item_and_today_says_when_it_shows_only_some(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Busy")
    for n in range(9):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="risk", field_name="create",
            proposed_value={"description": f"Risk {n}", "severity": "medium"}, rationale="x", evidence_refs=[],
        )

    resp = client.get(f"/orgs/{org_id}/today")

    assert '<span class="rail-count" aria-label="9 open">9</span>' in resp.text
    assert "9 things need you." in resp.text
    assert "Showing 3 current suggestions" in resp.text  # 3 of Busy's 9, the rest on its page
    assert "6 more on Busy" in resp.text


def test_project_page_leads_with_that_projects_open_items_only(client, pg_conn, org_id):
    _contradiction(pg_conn, org_id)
    project_id = str(pg_conn.execute(
        "SELECT id FROM projects WHERE org_id = %s AND project_name = 'Customer Launch'", (org_id,),
    ).fetchone()["id"])
    other = seed_project(pg_conn, org_id, "Elsewhere")
    create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=other, target_type="risk", field_name="create",
        proposed_value={"description": "Unrelated risk", "severity": "medium"}, rationale="x", evidence_refs=[],
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")

    assert resp.status_code == 200
    assert "Needs attention" in resp.text
    assert "Conflicting target completion date for Customer Launch" in resp.text
    assert "Unrelated risk" not in resp.text


def test_today_summary_says_one_suggestion_not_one_suggestions():
    from jinja2 import Template
    from pathlib import Path
    source = Path(__file__).resolve().parents[2] / "webapp" / "templates" / "today.html"
    line = next(text for text in source.read_text(encoding="utf-8").splitlines() if "Showing {{ shown }} current" in text)
    render = lambda shown: Template(line).render(open_count=4, shown=shown, day_sections={"earlier_total": 0})  # noqa: E731
    assert "Showing 1 current suggestion." in render(1)
    assert "Showing 3 current suggestions." in render(3)
