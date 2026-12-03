"""A waiting suggestion that loses its source leaves a generic "needs recheck" notice on Today, for the
people who could read that source -- instead of vanishing as if the issue had gone away."""

import json

from pmo_agents import today_scan
from pmo_agents.portfolio_intelligence import source_rechecks
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.source_access import set_message_access
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project

SECRET = "Specialist PRIVATE-MARGIN-73 double-booked on Oct 12"


def _owner(conn, org):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES ('recheck-owner@example.com', 'x') RETURNING id").fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (uid, org))
    return uid


def _message(conn, org, *, owner=None):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'email', 'Dana', %s, %s, %s) RETURNING id",
        (org, SECRET, owner is not None, owner),
    ).fetchone()["id"])


def _suggestion(conn, org, project, message):
    return create_state_change_proposal(
        conn, org_id=org, project_id=project, target_type="issue", field_name="create",
        proposed_value={"description": SECRET, "severity": "medium"}, rationale=SECRET,
        inbox_message_id=message, evidence_refs=[{"inbox_message_id": message, "excerpt": SECRET}],
    )


def _queue(conn, org, user):
    return AttentionView(conn, org, user).queue(limit=20)


def test_withdrawn_source_turns_the_suggestion_into_a_generic_notice(pg_conn, org_id, member_id):
    admin = _owner(pg_conn, org_id)
    project = seed_project(pg_conn, org_id, "Vega")
    message = _message(pg_conn, org_id)
    proposal = _suggestion(pg_conn, org_id, project, message)
    assert [i["id"] for i in _queue(pg_conn, org_id, admin)] == [proposal]

    set_message_access(pg_conn, org_id, message, actor_user_id=admin, mode="revoked")
    assert _queue(pg_conn, org_id, admin) == []  # hidden, as before
    assert today_scan.run_checks(pg_conn, org_id)["source_rechecks"] == 1

    [notice] = _queue(pg_conn, org_id, admin)
    assert notice["kind"] == "source_recheck" and notice["projects"][0]["name"] == "Vega"
    assert notice["headline"] == source_rechecks.HEADLINE
    assert "PRIVATE-MARGIN-73" not in json.dumps(notice, default=str)
    detail = AttentionView(pg_conn, org_id, admin).item("finding", str(notice["id"]))
    assert detail["evidence"] == [] and "PRIVATE-MARGIN-73" not in json.dumps(detail, default=str)
    # A withdrawn shared source keeps no record of its readers: only the org owners are told.
    assert _queue(pg_conn, org_id, member_id) == []

    assert today_scan.run_checks(pg_conn, org_id)["source_rechecks"] == 0  # one notice per suggestion


def test_deleted_source_notice_goes_to_its_former_readers_only(pg_conn, org_id, member_id):
    admin = _owner(pg_conn, org_id)
    project = seed_project(pg_conn, org_id, "Vega")
    shared, personal = _message(pg_conn, org_id), _message(pg_conn, org_id, owner=member_id)
    _suggestion(pg_conn, org_id, project, shared)
    _suggestion(pg_conn, org_id, project, personal)
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = ANY(%s::uuid[])", ([shared, personal],))

    source_rechecks.refresh(pg_conn, org_id)

    assert len(_queue(pg_conn, org_id, member_id)) == 2   # read both while they were current
    assert len(_queue(pg_conn, org_id, admin)) == 1       # never could read the member's personal email


def test_notice_resolves_when_the_source_returns_or_the_suggestion_is_decided(pg_conn, org_id):
    admin = _owner(pg_conn, org_id)
    project = seed_project(pg_conn, org_id, "Vega")
    first, second = _message(pg_conn, org_id), _message(pg_conn, org_id)
    returning, decided = _suggestion(pg_conn, org_id, project, first), _suggestion(pg_conn, org_id, project, second)
    for m in (first, second):
        set_message_access(pg_conn, org_id, m, actor_user_id=admin, mode="revoked")
    assert source_rechecks.refresh(pg_conn, org_id) == {"opened": 2, "resolved": 0}

    set_message_access(pg_conn, org_id, first, actor_user_id=admin, mode="org")
    pg_conn.execute("UPDATE state_change_proposals SET status = 'rejected' WHERE id = %s", (decided,))
    assert source_rechecks.refresh(pg_conn, org_id) == {"opened": 0, "resolved": 2}
    assert [i["id"] for i in _queue(pg_conn, org_id, admin)] == [returning]


def test_a_dismissed_notice_stays_dismissed(pg_conn, org_id):
    admin = _owner(pg_conn, org_id)
    project = seed_project(pg_conn, org_id, "Vega")
    message = _message(pg_conn, org_id)
    _suggestion(pg_conn, org_id, project, message)
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'superseded' WHERE id = %s", (message,))
    source_rechecks.refresh(pg_conn, org_id)
    pg_conn.execute("UPDATE portfolio_findings SET status = 'dismissed' WHERE finding_type = 'source_recheck' AND org_id = %s", (org_id,))

    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0
    assert _queue(pg_conn, org_id, admin) == []


def test_suggestions_on_the_same_sources_share_one_notice(pg_conn, org_id, member_id):
    admin = _owner(pg_conn, org_id)
    project = seed_project(pg_conn, org_id, "Vega")
    shared, personal = _message(pg_conn, org_id), _message(pg_conn, org_id, owner=member_id)
    _suggestion(pg_conn, org_id, project, shared)
    _suggestion(pg_conn, org_id, project, shared)
    create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project, target_type="risk", field_name="create",
        proposed_value={"description": SECRET, "severity": "low"}, rationale=SECRET,
        evidence_refs=[{"inbox_message_id": shared}, {"inbox_message_id": personal}],
    )
    pg_conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = %s", (shared,))

    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 2
    # the two shared-only suggestions are one notice for everyone who read the shared source; the one
    # that also rested on the member's personal email is a separate notice, for that member only
    assert len(_queue(pg_conn, org_id, admin)) == 1
    assert len(_queue(pg_conn, org_id, member_id)) == 2

    # a later suggestion on the same sources joins the open notice rather than adding another
    _suggestion(pg_conn, org_id, project, shared)
    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0
    assert len(_queue(pg_conn, org_id, admin)) == 1


def _recheck_after(conn, org, project, how, owner=None):
    """A suggestion whose source was edited, deleted or withdrawn, and its notice."""
    message = _message(conn, org, owner=owner)
    _suggestion(conn, org, project, message)
    if how == "revoked":
        conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (message,))
    else:
        conn.execute("UPDATE inbox_messages SET source_state = %s WHERE id = %s", (how, message))
    source_rechecks.refresh(conn, org)


def test_only_edited_or_deleted_org_wide_sources_are_offered_for_settling(pg_conn, org_id, member_id):
    vega, lyra, atlas = (seed_project(pg_conn, org_id, n) for n in ("Vega", "Lyra", "Atlas"))
    _recheck_after(pg_conn, org_id, vega, "superseded")
    _recheck_after(pg_conn, org_id, lyra, "revoked")
    _recheck_after(pg_conn, org_id, atlas, "deleted", owner=member_id)

    [offered] = source_rechecks.settleable(pg_conn, org_id, vega)
    assert offered["previously"] == [SECRET]
    assert source_rechecks.settleable(pg_conn, org_id, lyra) == []    # access withdrawn: a person closes it
    assert source_rechecks.settleable(pg_conn, org_id, atlas) == []   # someone's personal email


def test_newer_evidence_settles_a_recheck_only_by_quoting_it(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.project_evidence import propose_from_project_evidence
    from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result

    grant_entitlement(pg_conn, org_id, "project_signals")
    vega = seed_project(pg_conn, org_id, "Vega")
    _recheck_after(pg_conn, org_id, vega, "superseded")
    confirm = "Vega owner confirms the schema is received and integration testing passed."
    mid = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'email', 'Kim', %s) RETURNING id",
                              (org_id, confirm)).fetchone()["id"])
    pg_conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id) VALUES (%s, %s)", (vega, mid))
    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "settle_recheck", {"recheck": "R9", "reason": "x", "excerpt": "schema is received"}),
            ("c2", "settle_recheck", {"recheck": "R1", "reason": "x", "excerpt": "the schema arrived yesterday"}),
            ("c3", "settle_recheck", {"recheck": "R1", "reason": "Confirmed received.", "excerpt": "the schema is received"}),
        ]),
        text_result("Done."),
    ])

    propose_from_project_evidence(pg_conn, org_id, vega, llm_client=llm)

    assert "[R1] previously suggested: " + SECRET in llm.sent_messages_log[0][0]["content"]
    results = str(llm.sent_messages_log[-1])
    assert "must be one of the listed labels" in results and "not found verbatim" in results
    row = pg_conn.execute("SELECT status, evidence_refs FROM portfolio_findings WHERE finding_type = 'source_recheck' AND org_id = %s",
                          (org_id,)).fetchone()
    assert row["status"] == "resolved" and row["evidence_refs"][-1]["settled_by"]["inbox_message_id"] == mid
    assert source_rechecks.refresh(pg_conn, org_id)["opened"] == 0   # settled stays settled
