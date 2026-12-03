from pmo_agents.workspace_discovery import (
    create_project_from_candidate,
    fetch_candidate_evidence,
    fetch_discovery_review,
    link_candidate_to_project,
    name_similarity,
    refresh_workspace_discovery,
)


def _message(conn, org_id, source, author, body):
    return str(
        conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (org_id, source, author, body),
        ).fetchone()["id"]
    )


def _suggestion(conn, org_id, message_id, name, rationale):
    conn.execute(
        "INSERT INTO project_suggestions "
        "(org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, %s, %s, 'open')",
        (org_id, message_id, name, rationale),
    )


def _project(conn, org_id, name):
    return str(
        conn.execute(
            "INSERT INTO projects (org_id, project_name, status) "
            "VALUES (%s, %s, 'finalized') RETURNING id",
            (org_id, name),
        ).fetchone()["id"]
    )


def test_similar_source_names_group_into_one_candidate(pg_conn, org_id):
    a = _message(
        pg_conn, org_id, "email", "vp@example.com",
        "Customer Portal needs a broader rollout plan by 2026-11-15.",
    )
    b = _message(
        pg_conn, org_id, "chat", "pm@example.com",
        "Customer Portal Phase 2 needs security and enablement coordination.",
    )
    _suggestion(pg_conn, org_id, a, "Customer Portal", "Substantial rollout work is described.")
    _suggestion(pg_conn, org_id, b, "Customer Portal Phase 2", "A coordinated second phase is underway.")

    result = refresh_workspace_discovery(pg_conn, org_id)
    review = fetch_discovery_review(pg_conn, org_id)

    assert result["candidates"] == 1
    assert len(review["candidates"]) == 1
    candidate = review["candidates"][0]
    assert candidate["evidence_count"] == 2
    assert set(candidate["aliases"]) == {"Customer Portal", "Customer Portal Phase 2"}
    assert str(candidate["inferred_target_date"]) == "2026-11-15"


def test_uncertain_existing_project_match_becomes_question_not_merge(pg_conn, org_id):
    _project(pg_conn, org_id, "Customer Portal")
    msg = _message(
        pg_conn, org_id, "meeting_transcript", "Program review",
        "Portal Migration still needs data mapping and stakeholder coordination.",
    )
    _suggestion(pg_conn, org_id, msg, "Portal Migration", "This appears to be substantial coordinated work.")

    result = refresh_workspace_discovery(pg_conn, org_id)
    review = fetch_discovery_review(pg_conn, org_id)

    assert result["ambiguities"] == 1
    candidate = review["candidates"][0]
    assert candidate["status"] == "proposed"
    assert candidate["likely_project_id"] is None
    assert "Customer Portal" in candidate["ambiguity_reason"]
    assert "same work" in review["ambiguities"][0]["question"]


def test_high_confidence_name_match_is_proposed_but_not_auto_linked(pg_conn, org_id):
    project_id = _project(pg_conn, org_id, "Customer Portal")
    msg = _message(pg_conn, org_id, "email", "owner@example.com", "Customer Portal work continues.")
    _suggestion(pg_conn, org_id, msg, "Customer Portal", "Existing substantial work is being discussed.")

    refresh_workspace_discovery(pg_conn, org_id)
    candidate = fetch_discovery_review(pg_conn, org_id)["candidates"][0]

    assert str(candidate["likely_project_id"]) == project_id
    assert candidate["status"] == "proposed"

    link_candidate_to_project(
        pg_conn, org_id, str(candidate["id"]), project_id, "reviewer@example.com"
    )
    linked = pg_conn.execute(
        "SELECT status, likely_project_id FROM discovered_work WHERE id = %s",
        (candidate["id"],),
    ).fetchone()
    assert linked["status"] == "linked"
    assert str(linked["likely_project_id"]) == project_id

    refreshed = refresh_workspace_discovery(pg_conn, org_id)
    assert refreshed["candidates"] == 0
    assert fetch_discovery_review(pg_conn, org_id)["candidates"] == []


def test_name_similarity_is_conservative_for_unrelated_work():
    assert name_similarity("Customer Portal", "Customer Portal Phase 2") >= 0.70
    assert name_similarity("Customer Portal", "Payroll Migration") == 0.0


def test_human_confirmed_alias_is_reused_for_future_signals(pg_conn, org_id):
    project_id = _project(pg_conn, org_id, "Customer Portal")
    first = _message(
        pg_conn, org_id, "chat", "pm@example.com",
        "Customer Portal Phase 2 needs coordinated rollout work.",
    )
    _suggestion(
        pg_conn, org_id, first, "Customer Portal Phase 2",
        "The signal describes substantial portal rollout work.",
    )
    refresh_workspace_discovery(pg_conn, org_id)
    candidate = fetch_discovery_review(pg_conn, org_id)["candidates"][0]
    link_candidate_to_project(
        pg_conn, org_id, str(candidate["id"]), project_id, "reviewer@example.com"
    )

    aliases = pg_conn.execute(
        "SELECT alias FROM project_aliases WHERE project_id = %s", (project_id,)
    ).fetchall()
    assert "Customer Portal Phase 2" in {row["alias"] for row in aliases}

    second = _message(
        pg_conn, org_id, "email", "lead@example.com",
        "Customer Portal Phase 2 security review is now scheduled.",
    )
    _suggestion(
        pg_conn, org_id, second, "Customer Portal Phase 2",
        "The signal describes ongoing coordinated portal work.",
    )
    refresh_workspace_discovery(pg_conn, org_id)
    future = fetch_discovery_review(pg_conn, org_id)["candidates"][0]

    assert str(future["likely_project_id"]) == project_id
    assert future["project_match_confidence"] == 1.0


def test_different_names_group_when_source_context_supports_same_work(pg_conn, org_id):
    a = _message(
        pg_conn, org_id, "email", "lead@example.com",
        "Customer Portal needs security review, training, and launch readiness.",
    )
    b = _message(
        pg_conn, org_id, "meeting_transcript", "CX review",
        "CX Portal launch readiness still depends on security sign-off and training.",
    )
    _suggestion(
        pg_conn, org_id, a, "Customer Portal",
        "Coordinated portal launch work across security and training.",
    )
    _suggestion(
        pg_conn, org_id, b, "CX Portal",
        "Coordinated portal launch work across security and training.",
    )

    result = refresh_workspace_discovery(pg_conn, org_id)
    review = fetch_discovery_review(pg_conn, org_id)

    assert result["candidates"] == 1
    assert set(review["candidates"][0]["aliases"]) == {"Customer Portal", "CX Portal"}


def test_shared_generic_name_token_does_not_merge_unrelated_work(pg_conn, org_id):
    a = _message(
        pg_conn, org_id, "email", "hr@example.com",
        "HR Portal benefits enrollment content needs legal review.",
    )
    b = _message(
        pg_conn, org_id, "chat", "sales@example.com",
        "Customer Portal launch needs API regression testing.",
    )
    _suggestion(pg_conn, org_id, a, "HR Portal", "Benefits enrollment portal work.")
    _suggestion(pg_conn, org_id, b, "Customer Portal", "Customer launch portal work.")

    result = refresh_workspace_discovery(pg_conn, org_id)

    assert result["candidates"] == 2


def test_create_project_from_candidate_prefills_inferred_structure_and_preserves_evidence(pg_conn, org_id):
    msg = str(
        pg_conn.execute(
            """
            INSERT INTO inbox_messages (
              org_id, source, author, actor_role, body, source_reliability
            )
            VALUES (
              %s, 'email', 'vp@example.com', 'executive sponsor',
              'Customer Portal launch is targeted for 2026-11-15 and needs security and training coordination.',
              0.9
            )
            RETURNING id
            """,
            (org_id,),
        ).fetchone()["id"]
    )
    _suggestion(
        pg_conn,
        org_id,
        msg,
        "Customer Portal",
        "The signal describes coordinated launch work spanning security and training.",
    )
    refresh_workspace_discovery(pg_conn, org_id)
    candidate = fetch_discovery_review(pg_conn, org_id)["candidates"][0]

    project_id = create_project_from_candidate(
        pg_conn, org_id, str(candidate["id"]), "reviewer@example.com"
    )

    project = pg_conn.execute(
        """
        SELECT project_name, sponsor, target_completion_date, problem_statement,
               intake_confidence, status
        FROM projects WHERE id = %s
        """,
        (project_id,),
    ).fetchone()
    assert project["project_name"] == "Customer Portal"
    assert project["sponsor"] == "vp@example.com"
    assert project["target_completion_date"] == "2026-11-15"
    assert project["status"] == "draft"
    assert project["intake_confidence"]["project_name"] == "confirmed"
    assert project["intake_confidence"]["sponsor"] == "inferred"

    evidence = pg_conn.execute(
        "SELECT inbox_message_id FROM project_evidence_links WHERE project_id = %s",
        (project_id,),
    ).fetchall()
    assert {str(row["inbox_message_id"]) for row in evidence} == {msg}

    aliases = pg_conn.execute(
        "SELECT alias FROM project_aliases WHERE project_id = %s",
        (project_id,),
    ).fetchall()
    assert "Customer Portal" in {row["alias"] for row in aliases}

    candidate_row = pg_conn.execute(
        "SELECT status, likely_project_id FROM discovered_work WHERE id = %s",
        (candidate["id"],),
    ).fetchone()
    assert candidate_row["status"] == "linked"
    assert str(candidate_row["likely_project_id"]) == project_id



def test_discovered_work_preserves_native_source_permalink(pg_conn, org_id, member_id):
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (member_id, org_id),
    )
    url = "https://app.smartsheet.com/sheets/abc?rowId=9001"
    message_id = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, author, body, source_url, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'owner@example.com',
                   'Smartsheet: Customer Launch Plan\nTask: SSO cutover\nStatus: At Risk',
                   %s, true, %s)
           RETURNING id""",
        (org_id, url, member_id),
    ).fetchone()["id"])
    _suggestion(
        pg_conn, org_id, message_id, "Customer Launch",
        "The sheet row describes coordinated launch work with an at-risk SSO cutover.",
    )

    assert refresh_workspace_discovery(pg_conn, org_id)["candidates"] == 1
    candidate = fetch_discovery_review(pg_conn, org_id, member_id)["candidates"][0]
    evidence = fetch_candidate_evidence(
        pg_conn, org_id, str(candidate["id"]), member_id
    )

    assert len(evidence) == 1
    assert evidence[0]["source"] == "smartsheet_signal"
    assert evidence[0]["source_url"] == url
