from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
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


def _message(conn, org_id, source, author, body):
    return str(
        conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body, source_reliability) "
            "VALUES (%s, %s, %s, %s, 0.8) RETURNING id",
            (org_id, source, author, body),
        ).fetchone()["id"]
    )


def _conflict(conn, org_id, viewer):
    project_id = _project(conn, org_id, "Customer Launch")
    email = _message(conn, org_id, "outlook_email", "vp@example.com", "Move launch to 2026-10-19.")
    meeting = _message(conn, org_id, "meeting_transcript", "Readiness meeting", "Still planning 2026-10-12.")
    later = create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-19",
        rationale="Sponsor email named a later date.",
        evidence_refs=[{"source": "outlook_email", "message_id": email}], confidence=0.9,
    )
    create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-10-12",
        rationale="Meeting kept the original date.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": meeting}], confidence=0.8,
    )
    detect_proposal_contradictions(conn, org_id)
    promote_open_contradictions_to_attention(conn, org_id)
    finding = next(i for i in AttentionView(conn, org_id, viewer).queue() if i["kind"] == "contradiction")
    return finding, later


def test_contradiction_headline_names_the_field_and_project(pg_conn, org_id, member_id):
    finding, _ = _conflict(pg_conn, org_id, member_id)
    assert finding["headline"] == "Conflicting target completion date for Customer Launch"
    assert finding["detail_type"] == "finding"


def test_contradiction_detail_traces_both_claims_to_their_source_messages(pg_conn, org_id, member_id):
    finding, _ = _conflict(pg_conn, org_id, member_id)
    detail = AttentionView(pg_conn, org_id, member_id).item("finding", str(finding["id"]))

    assert detail["headline"] == "Conflicting target completion date for Customer Launch"
    by_source = {e["source"]: e for e in detail["evidence"]}
    assert by_source["outlook_email"]["text"] == "Move launch to 2026-10-19."
    assert by_source["outlook_email"]["context"] == "Says the target completion date is 2026-10-19"
    assert by_source["meeting_transcript"]["is_meeting"] is True
    kinds = [kind for _, kind in detail["reasoning"]]
    assert kinds[0] == "evidence" and kinds[-1] == "policy"


def test_proposal_detail_shows_the_change_and_links_back_to_the_conflict(pg_conn, org_id, member_id):
    finding, proposal_id = _conflict(pg_conn, org_id, member_id)
    detail = AttentionView(pg_conn, org_id, member_id).item("proposal", proposal_id)

    assert detail["headline"] == "Set Customer Launch target date to Oct 19, 2026"
    assert detail["change"] == {"field": "target completion date", "current": None, "proposed": "2026-10-19"}
    assert detail["evidence"][0]["author"] == "vp@example.com"
    assert detail["related_finding_id"] == str(finding["id"])


def test_cross_project_detail_shows_the_source_risk_and_the_link(pg_conn, org_id, member_id):
    source = _project(pg_conn, org_id, "API Program")
    target = _project(pg_conn, org_id, "Customer Launch")
    pg_conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, "
        "description, confidence) VALUES (%s, %s, %s, 'dependency', 'Launch testing waits on the API.', 1.0)",
        (org_id, source, target),
    )
    pg_conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date, still_open, suggested_action) VALUES (%s, 'api-slip', "
        "'API delivery may slip five days.', 'schedule', 'high', CURRENT_DATE, true, 'Confirm the date.')",
        (source,),
    )
    refresh_cross_project_findings(pg_conn, org_id)
    finding = next(i for i in AttentionView(pg_conn, org_id, member_id).queue() if i["kind"] == "cross_project_impact")

    detail = AttentionView(pg_conn, org_id, member_id).item("finding", str(finding["id"]))

    labels = [f["label"] for f in detail["facts"]]
    assert labels == ["Open risk in API Program", "How API Program and Customer Launch are linked"]
    assert detail["facts"][0]["text"] == "API delivery may slip five days."
    assert [kind for _, kind in detail["reasoning"]] == ["evidence", "evidence", "inference"]


def test_decision_detail_states_the_expected_outcome(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id, "Migration")
    decision_id = str(
        pg_conn.execute(
            "INSERT INTO decision_records (org_id, project_id, decision_text, status, decided_at, rationale, "
            "actor, outcome_status, expected_outcome) VALUES (%s, %s, 'Move launch one week', 'active', now(), "
            "'Protect regression testing', 'VP Product', 'pending', "
            "'{\"goal\": \"Restore the test window\", \"success_signal\": \"five test days\"}'::jsonb) RETURNING id",
            (org_id, project_id),
        ).fetchone()["id"]
    )

    detail = AttentionView(pg_conn, org_id, member_id).item("decision", decision_id)

    assert detail["kind"] == "decision_outcome"
    texts = " ".join(text for text, _ in detail["reasoning"])
    assert "Restore the test window" in texts and "five test days" in texts


def test_detail_is_scoped_to_the_org(pg_conn, org_id, member_id):
    finding, proposal_id = _conflict(pg_conn, org_id, member_id)
    other_org = str(
        pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Other', true) RETURNING id").fetchone()["id"]
    )

    assert AttentionView(pg_conn, other_org, member_id).item("finding", str(finding["id"])) is None
    assert AttentionView(pg_conn, other_org, member_id).item("proposal", proposal_id) is None
    assert AttentionView(pg_conn, org_id, member_id).item("unknown", proposal_id) is None


def _personal_email(conn, org_id, body):
    """A message pulled from one person's connected mailbox, recorded with its owner (migration 069)."""
    user_id = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"]
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    return str(
        conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, "
            "is_personal, owner_user_id) VALUES (%s, 'google_email', 'ceo@example.com', %s, 'ext-1', "
            "'conn-1', true, %s) RETURNING id",
            (org_id, body, user_id),
        ).fetchone()["id"]
    )


def test_shared_messages_stay_readable(pg_conn, org_id, member_id):
    project_id = _project(pg_conn, org_id, "Launch")
    message_id = _message(pg_conn, org_id, "chat", "Sam", "Team agreed to move the date.")
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-11-01", rationale="Chat named a date.",
        evidence_refs=[{"source": "chat", "message_id": message_id}],
    )
    [evidence] = AttentionView(pg_conn, org_id, member_id).item("proposal", proposal_id)["evidence"]
    assert evidence["restricted"] is False
    assert evidence["text"] == "Team agreed to move the date."


def _owner_of(conn, message_id):
    return str(conn.execute("SELECT owner_user_id FROM inbox_messages WHERE id = %s", (message_id,)).fetchone()["owner_user_id"])


def _someone_else(conn):
    return str(
        conn.execute("INSERT INTO users (email, password_hash) VALUES ('other@example.com', 'x') RETURNING id").fetchone()["id"]
    )


def _personal_proposal(conn, org_id):
    project_id = _project(conn, org_id, "Launch")
    message_id = _personal_email(conn, org_id, "Confidential: board wants the launch moved.")
    proposal_id = create_state_change_proposal(
        conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-11-01", rationale="Email named a date.",
        evidence_refs=[{"source": "google_email", "message_id": message_id, "excerpt": "board wants the launch moved"}],
    )
    return proposal_id, _owner_of(conn, message_id)


def test_item_built_on_someone_elses_email_is_hidden_from_other_viewers(pg_conn, org_id):
    proposal_id, _ = _personal_proposal(pg_conn, org_id)
    other = _someone_else(pg_conn)

    assert AttentionView(pg_conn, org_id, other).item("proposal", proposal_id) is None
    assert all(str(i["id"]) != proposal_id for i in AttentionView(pg_conn, org_id, other).queue())


def test_owner_of_the_email_sees_the_item_with_its_text(pg_conn, org_id):
    proposal_id, owner = _personal_proposal(pg_conn, org_id)

    [evidence] = AttentionView(pg_conn, org_id, owner).item("proposal", proposal_id)["evidence"]
    assert evidence["restricted"] is False
    assert evidence["text"] == "Confidential: board wants the launch moved."
    item = next(i for i in AttentionView(pg_conn, org_id, owner).queue() if str(i["id"]) == proposal_id)
    assert item["proposal"]["evidence_refs"][0]["excerpt"] == "board wants the launch moved"


def test_conflict_resting_on_a_personal_email_is_hidden_from_other_viewers(pg_conn, org_id):
    project_id = _project(pg_conn, org_id, "Launch")
    personal = _personal_email(pg_conn, org_id, "Move launch to 2026-10-19.")
    shared = _message(pg_conn, org_id, "meeting_transcript", "Readiness meeting", "Still planning 2026-10-12.")
    for value, message_id in (("2026-10-19", personal), ("2026-10-12", shared)):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="Named a date.",
            evidence_refs=[{"source": "x", "message_id": message_id}], confidence=0.9,
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)
    owner, other = _owner_of(pg_conn, personal), _someone_else(pg_conn)

    [finding] = [i for i in AttentionView(pg_conn, org_id, owner).queue() if i["kind"] == "contradiction"]
    assert not [i for i in AttentionView(pg_conn, org_id, other).queue() if i["kind"] == "contradiction"]
    assert AttentionView(pg_conn, org_id, other).item("finding", str(finding["id"])) is None
    assert AttentionView(pg_conn, org_id, owner).item("finding", str(finding["id"])) is not None



def test_proposal_from_someone_elses_email_is_hidden_even_when_it_cites_nothing(pg_conn, org_id):
    # The proposed value and rationale restate the message the proposal came from, so that message
    # counts as a source even when evidence_refs doesn't cite it.
    project_id = _project(pg_conn, org_id, "Launch")
    message_id = _personal_email(pg_conn, org_id, "Confidential: board wants the launch moved.")
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="project",
        field_name="target_completion_date", proposed_value="2026-11-01", rationale="Board wants it moved.",
        inbox_message_id=message_id, evidence_refs=[],
    )
    owner, other = _owner_of(pg_conn, message_id), _someone_else(pg_conn)

    assert AttentionView(pg_conn, org_id, other).item("proposal", proposal_id) is None
    assert AttentionView(pg_conn, org_id, owner).item("proposal", proposal_id) is not None


def test_project_attention_hides_items_from_viewers_who_cant_read_their_sources(pg_conn, org_id):
    proposal_id, owner = _personal_proposal(pg_conn, org_id)
    project_id = str(
        pg_conn.execute("SELECT project_id FROM state_change_proposals WHERE id = %s", (proposal_id,)).fetchone()["project_id"]
    )
    other = _someone_else(pg_conn)

    assert [str(i["id"]) for i in AttentionView(pg_conn, org_id, owner).queue(limit=500, project_ids=[project_id])] == [proposal_id]
    assert AttentionView(pg_conn, org_id, other).queue(limit=500, project_ids=[project_id]) == []

