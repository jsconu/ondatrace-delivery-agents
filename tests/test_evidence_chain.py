from pmo_agents.portfolio_intelligence.attention_view import AttentionView, members_who_can_see
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.evidence_chain import item_readers, source_links
from pmo_agents.source_access import EVERYONE
from pmo_agents.project_members import set_project_member
from pmo_agents.state_change_proposals import create_state_change_proposal

import pytest


def _user(conn, email):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])


def _project(conn, org_id, name="Launch"):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id", (org_id, name),
    ).fetchone()["id"])


def _message(conn, org_id, body, owner=None):
    if owner:
        conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (owner, org_id))
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, %s, 'someone', %s, %s, %s) RETURNING id",
        (org_id, "google_email" if owner else "chat", body, owner is not None, owner),
    ).fetchone()["id"])


def _proposal(conn, org_id, project_id, value, message_ids):
    return create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value=value, rationale="Named a date.",
        evidence_refs=[{"source": "x", "message_id": m} for m in message_ids], confidence=0.9,
    )


def _finding_id(conn, org_id):
    detect_proposal_contradictions(conn, org_id)
    promote_open_contradictions_to_attention(conn, org_id)
    return str(conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'", (org_id,),
    ).fetchone()["id"])


def test_a_conflict_is_traced_to_both_sides_with_what_each_claims(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    a = _message(pg_conn, org_id, "Launch on the 19th.")
    b = _message(pg_conn, org_id, "Still the 12th.")
    _proposal(pg_conn, org_id, project_id, "2026-10-19", [a])
    _proposal(pg_conn, org_id, project_id, "2026-10-12", [b])
    finding = _finding_id(pg_conn, org_id)

    links = source_links(pg_conn, org_id, [("finding", finding)])[("finding", finding)]

    assert {(l.message_id, l.context) for l in links} == {
        (a, "Says the target completion date is 2026-10-19"),
        (b, "Says the target completion date is 2026-10-12"),
    }


def test_item_readers_resolves_many_items_at_once(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    alice, bob = _user(pg_conn, "alice@example.com"), _user(pg_conn, "bob@example.com")
    shared = _proposal(pg_conn, org_id, project_id, "2026-10-01", [_message(pg_conn, org_id, "shared")])
    alices = _proposal(pg_conn, org_id, project_id, "2026-10-02", [_message(pg_conn, org_id, "a", alice)])
    both = _proposal(
        pg_conn, org_id, project_id, "2026-10-03",
        [_message(pg_conn, org_id, "a2", alice), _message(pg_conn, org_id, "b", bob)],
    )
    missing = "00000000-0000-0000-0000-000000000000"

    result = item_readers(pg_conn, org_id, [("proposal", i) for i in (shared, alices, both, missing)])

    assert result[("proposal", shared)] is EVERYONE
    assert result[("proposal", alices)] == frozenset({alice})
    assert result[("proposal", both)] == frozenset()
    assert result[("proposal", missing)] is EVERYONE


def test_queue_fills_past_items_the_viewer_cannot_see(pg_conn, org_id):
    """Proposals are ordered oldest first; 60 hidden ones come before the visible ones, more than a
    page, and the queue still fills."""
    project_id = _project(pg_conn, org_id)
    owner, viewer = _user(pg_conn, "owner@example.com"), _user(pg_conn, "viewer@example.com")
    hidden = [
        _proposal(pg_conn, org_id, project_id, f"2027-01-{n % 28 + 1:02d}", [_message(pg_conn, org_id, f"p{n}", owner)])
        for n in range(60)
    ]
    pg_conn.execute(
        "UPDATE state_change_proposals SET created_at = created_at - interval '1 day' WHERE id = ANY(%s::uuid[])",
        (hidden,),
    )
    visible = [
        _proposal(pg_conn, org_id, project_id, f"2027-02-0{n + 1}", [_message(pg_conn, org_id, f"s{n}")])
        for n in range(3)
    ]

    queue = AttentionView(pg_conn, org_id, viewer).queue(limit=3)

    assert sorted(i["id"] for i in queue) == sorted(visible)


def test_a_view_needs_a_viewer(pg_conn, org_id):
    with pytest.raises(ValueError):
        AttentionView(pg_conn, org_id, "")


def test_view_rejects_bad_types_and_ids(pg_conn, org_id, member_id):
    view = AttentionView(pg_conn, org_id, member_id)
    assert view.item("task", "00000000-0000-0000-0000-000000000000") is None
    assert view.item("finding", "not-an-id") is None
    assert view.can_see("finding", "not-an-id") is False


def test_owner_is_told_only_they_can_see_it(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    owner = _user(pg_conn, "owner@example.com")
    mine = _proposal(pg_conn, org_id, project_id, "2026-10-02", [_message(pg_conn, org_id, "a", owner)])
    shared = _proposal(pg_conn, org_id, project_id, "2026-10-03", [_message(pg_conn, org_id, "b")])
    view = AttentionView(pg_conn, org_id, owner)

    flags = {i["id"]: i["only_you"] for i in view.queue()}
    assert flags == {mine: True, shared: False}
    assert view.item("proposal", mine)["only_you"] is True
    assert view.item("proposal", shared)["only_you"] is False


def test_a_reference_to_an_unknown_message_hides_the_item(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id)
    proposal = _proposal(pg_conn, org_id, project_id, "2026-10-04", ["00000000-0000-0000-0000-00000000abcd"])

    assert item_readers(pg_conn, org_id, [("proposal", proposal)])[("proposal", proposal)] == frozenset()
    assert AttentionView(pg_conn, org_id, member_id).item("proposal", proposal) is None


def _scoped_member(conn, org_id, project_id):
    """A project manager without Portfolio access: their scope is just `project_id`."""
    user_id = str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('pm@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, false)", (user_id, org_id))
    set_project_member(conn, org_id, project_id, user_id, "manager")
    return user_id


def test_a_scoped_member_sees_only_their_projects_items_everywhere(pg_conn, org_id):
    mine = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Mine', 'finalized') RETURNING id", (org_id,),
    ).fetchone()["id"])
    theirs = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Theirs', 'finalized') RETURNING id", (org_id,),
    ).fetchone()["id"])
    own, other = [
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=pid, target_type="project", field_name="target_completion_date",
            proposed_value="2026-12-01", rationale="x", evidence_refs=[],
        )
        for pid in (mine, theirs)
    ]
    pm = _scoped_member(pg_conn, org_id, mine)

    view = AttentionView.for_member(pg_conn, org_id, pm)

    assert [str(i["id"]) for i in view.queue()] == [own]
    assert view.queue(project_ids=[theirs]) == []
    assert view.can_see("proposal", own) and not view.can_see("proposal", other)
    assert view.item("proposal", other) is None
    assert view.count() == 1
    assert set(view.summary_by_project()) == {mine}
    _, readers = members_who_can_see(pg_conn, org_id, [("proposal", own), ("proposal", other)])
    assert pm in {m["id"] for m in readers[("proposal", own)]}
    assert pm not in {m["id"] for m in readers[("proposal", other)]}


def test_someone_who_is_not_a_member_sees_nothing(pg_conn, org_id, member_id):
    create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=None, target_type="project", field_name="x",
        proposed_value="y", rationale="x", evidence_refs=[],
    )
    outsider = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('outsider@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    assert AttentionView.for_member(pg_conn, org_id, outsider).count() == 0
    assert AttentionView.for_member(pg_conn, org_id, member_id).count() == 1



def _meeting(conn, org_id, *, owner=None, source="teams"):
    if owner:
        conn.execute(
            "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (owner, org_id),
        )
    return str(conn.execute(
        "INSERT INTO meeting_records "
        "(org_id, source, external_id, title, status, transcript_text, owner_user_id) "
        "VALUES (%s, %s, gen_random_uuid()::text, 'Steering', 'queued', 'Evidence', %s) "
        "RETURNING id",
        (org_id, source, owner),
    ).fetchone()["id"])


def test_connected_meeting_evidence_restricts_derived_item_to_connection_owner(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    owner = _user(pg_conn, "meeting-owner@example.com")
    viewer = _user(pg_conn, "meeting-viewer@example.com")
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s), (%s, %s) ON CONFLICT DO NOTHING",
        (owner, org_id, viewer, org_id),
    )
    meeting_id = _meeting(pg_conn, org_id, owner=owner)
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-20",
        rationale="Meeting named the date.",
        evidence_refs=[{
            "type": "meeting_transcript", "meeting_id": meeting_id,
            "meeting_title": "Steering", "excerpt": "Delivery is October 20.",
        }],
    )

    assert item_readers(pg_conn, org_id, [("proposal", proposal)])[("proposal", proposal)] == frozenset({owner})
    assert AttentionView(pg_conn, org_id, owner).item("proposal", proposal) is not None
    assert AttentionView(pg_conn, org_id, viewer).item("proposal", proposal) is None


def test_manual_meeting_evidence_remains_org_readable(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id)
    meeting_id = _meeting(pg_conn, org_id, owner=None, source="manual")
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-20",
        rationale="Uploaded transcript named the date.",
        evidence_refs=[{"type": "meeting_transcript", "meeting_id": meeting_id, "excerpt": "Delivery is October 20."}],
    )

    assert item_readers(pg_conn, org_id, [("proposal", proposal)])[("proposal", proposal)] is EVERYONE
    assert AttentionView(pg_conn, org_id, member_id).item("proposal", proposal) is not None


def test_connected_meeting_owner_departure_hides_derived_item(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    owner = _user(pg_conn, "departing-meeting-owner@example.com")
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (owner, org_id),
    )
    meeting_id = _meeting(pg_conn, org_id, owner=owner)
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="status", proposed_value="blocked", rationale="Meeting evidence.",
        evidence_refs=[{"type": "meeting_transcript", "meeting_id": meeting_id, "excerpt": "We are blocked."}],
    )
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (owner, org_id))

    assert item_readers(pg_conn, org_id, [("proposal", proposal)])[("proposal", proposal)] == frozenset()
