"""Real DB tests for the private, user-initiated MCP evidence inbox.

All tests use synthetic records in the disposable test database and roll back.
"""
from uuid import uuid4
from pmo_agents import host_evidence_store as store
from tests.fixtures.portfolio_fixtures import seed_project


def _submit(conn, org, member, project, request_id=None, **changes):
    args = dict(
        project_id=project, host="claude", provider="slack",
        observation="Ticket ABC has a new deadline, according to a source.", 
        source_id="ABC-42", source_url="https://example.test/tickets/ABC-42",
        occurred_at="2026-11-10T12:00:00-07:00",
        request_id=request_id or str(uuid4()),
    )
    args.update(changes)
    return store.submit(conn, org, member, **args)


def test_submit_is_private_unverified_and_replay_safe(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Kestrel", status="finalized")
    request_id = str(uuid4())
    saved = _submit(pg_conn, org_id, member_id, project, request_id)
    assert saved["saved"] and saved["audience"] == "submitter_only"
    assert saved["verification_status"] == "unverified_by_ondatrace"
    assert saved["source_coverage"] == "unknown"
    assert store.list_private(pg_conn, org_id, member_id)["items"][0]["evidence_id"] == saved["evidence_id"]
    same = _submit(pg_conn, org_id, member_id, project, request_id)
    assert same["duplicate"] and same["evidence_id"] == saved["evidence_id"]
    assert "error" in _submit(pg_conn, org_id, member_id, project, request_id, observation="Different")
    assert pg_conn.execute("SELECT count(*) AS n FROM host_evidence_submissions").fetchone()["n"] == 1
    # The only copy in the project's memory is the person's own: nobody else may read it.
    rows = pg_conn.execute("SELECT is_personal, owner_user_id FROM inbox_messages WHERE org_id=%s", (org_id,)).fetchall()
    assert len(rows) == 1 and rows[0]["is_personal"] and str(rows[0]["owner_user_id"]) == member_id


def test_no_cross_member_or_cross_org_reads_and_deletes(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Kestrel")
    saved = _submit(pg_conn, org_id, member_id, project)
    other = str(pg_conn.execute(
        "INSERT INTO users (email,password_hash) VALUES ('other-host-reader@example.com','x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id,org_id) VALUES (%s,%s)", (other,org_id))
    assert store.list_private(pg_conn, org_id, other)["items"] == []
    assert store.delete_private(pg_conn, org_id, other, saved["evidence_id"])["deleted"] is False
    foreign = str(pg_conn.execute(
        "INSERT INTO orgs (name,is_pilot) VALUES ('Foreign host inbox',true) RETURNING id"
    ).fetchone()["id"])
    assert "error" in store.list_private(pg_conn, foreign, member_id)
    assert store.delete_private(pg_conn, foreign, member_id, saved["evidence_id"])["deleted"] is False
    assert store.delete_private(pg_conn, org_id, member_id, saved["evidence_id"])["deleted"] is True
    assert store.list_private(pg_conn, org_id, member_id)["items"] == []


def test_revoked_org_access_blocks_reads_and_new_submissions(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Kestrel")
    _submit(pg_conn, org_id, member_id, project)
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id=%s AND org_id=%s", (member_id,org_id))
    assert "error" in store.list_private(pg_conn, org_id, member_id)
    assert "error" in _submit(pg_conn, org_id, member_id, project)


def test_bad_project_or_insecure_source_link_does_not_persist(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Kestrel")
    assert "error" in _submit(pg_conn, org_id, member_id, str(uuid4()))
    assert "error" in _submit(pg_conn, org_id, member_id, project, source_url="http://bad.example")
    assert "error" in _submit(pg_conn, org_id, member_id, project, observation=" ")
    assert pg_conn.execute("SELECT count(*) AS n FROM host_evidence_submissions").fetchone()["n"] == 0


def test_expired_evidence_is_hidden_and_purgeable(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Kestrel")
    saved = _submit(pg_conn, org_id, member_id, project)
    pg_conn.execute("UPDATE host_evidence_submissions SET expires_at=now()-interval '1 day' WHERE id=%s",
                    (saved["evidence_id"],))
    assert store.list_private(pg_conn, org_id, member_id)["items"] == []
    assert store.purge_expired(pg_conn) == 1


def test_expired_notes_are_deleted_by_the_daily_cleanup(pg_conn, org_id, member_id):
    from pmo_agents.worker.jobs import _run_expire_mcp_sign_ins
    project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Cleanup', 'finalized') RETURNING id",
        (org_id,)).fetchone()["id"])
    for request, age in (("11111111-1111-4111-8111-111111111111", "31 days"), ("22222222-2222-4222-8222-222222222222", "1 day")):
        pg_conn.execute(
            "INSERT INTO host_evidence_submissions (org_id,user_id,project_id,request_id,host,provider,observation,"
            "content_hash,created_at,expires_at) VALUES (%s,%s,%s,%s,'claude','slack','note',%s,"
            "now() - %s::interval, now() - %s::interval + interval '30 days')",
            (org_id, member_id, project, request, "0" * 64, age, age))
    assert _run_expire_mcp_sign_ins(pg_conn, None, None)["host_evidence_deleted"] == 1
    assert pg_conn.execute("SELECT count(*) AS n FROM host_evidence_submissions WHERE org_id = %s",
                           (org_id,)).fetchone()["n"] == 1


def test_private_list_applies_project_revocation_before_page_limit(pg_conn, org_id):
    """A newer inaccessible note must never hide an older authorized one."""
    from pmo_agents.project_members import set_project_member, remove_project_member

    member = str(pg_conn.execute(
        "INSERT INTO users (email,password_hash) VALUES (%s,'x') RETURNING id",
        (f"host-limited-{uuid4().hex[:9]}@example.test",),
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (org_id,user_id,can_access_portfolio) VALUES (%s,%s,false)",
        (org_id,member),
    )
    allowed = seed_project(pg_conn,org_id,"Allowed")
    revoked = seed_project(pg_conn,org_id,"Later revoked")
    set_project_member(pg_conn,org_id,allowed,member,"member")
    set_project_member(pg_conn,org_id,revoked,member,"member")
    saved_allowed = _submit(pg_conn,org_id,member,allowed)
    saved_revoked = _submit(pg_conn,org_id,member,revoked)
    assert saved_allowed["saved"] and saved_revoked["saved"]
    # Revoke the most recent item's project after it has already been submitted.
    pg_conn.execute(
        "UPDATE host_evidence_submissions SET created_at=now()-interval '1 hour' WHERE id=%s",
        (saved_allowed["evidence_id"],),
    )
    remove_project_member(pg_conn,revoked,member)
    listing = store.list_private(pg_conn,org_id,member,limit=1)
    assert len(listing["items"]) == 1
    assert listing["items"][0]["evidence_id"] == saved_allowed["evidence_id"]
    assert saved_revoked["evidence_id"] not in str(listing)
    assert store.list_private(pg_conn,org_id,member,project_id=revoked).get("error")


def test_deleted_host_note_cannot_be_recreated_by_retry(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Replay protection")
    request = str(uuid4())
    original = _submit(pg_conn, org_id, member_id, project, request)
    assert original["saved"]
    assert store.delete_private(pg_conn, org_id, member_id, original["evidence_id"])["deleted"]

    # An interrupted host tool call may replay the *same* request after deletion.
    retry = _submit(pg_conn, org_id, member_id, project, request)
    assert "error" in retry and "deleted" in retry["error"].lower()
    assert store.list_private(pg_conn, org_id, member_id)["items"] == []

    # No submitted observation or provider reference survives the deletion.
    erased = pg_conn.execute(
        """SELECT observation,source_id,source_url,source_occurred_at,grant_id,
                  content_hash,deleted_at FROM host_evidence_submissions WHERE id=%s""",
        (original["evidence_id"],),
    ).fetchone()
    assert erased["deleted_at"] is not None
    assert erased["observation"] == "[deleted]"
    assert erased["source_id"] is None and erased["source_url"] is None
    assert erased["source_occurred_at"] is None and erased["grant_id"] is None
    assert erased["content_hash"] == "0" * 64
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM host_evidence_submissions WHERE org_id=%s",
        (org_id,),
    ).fetchone()["n"] == 1

    # A clearly new, consciously submitted note still works under a fresh ID.
    renewed = _submit(pg_conn, org_id, member_id, project)
    assert renewed["saved"] and renewed["evidence_id"] != original["evidence_id"]


def test_expired_deleted_request_marker_is_removed_by_purge(pg_conn, org_id, member_id):
    project = seed_project(pg_conn, org_id, "Retention")
    saved = _submit(pg_conn, org_id, member_id, project)
    assert store.delete_private(pg_conn, org_id, member_id, saved["evidence_id"])["deleted"]
    pg_conn.execute(
        "UPDATE host_evidence_submissions SET expires_at=now()-interval '1 day' WHERE id=%s",
        (saved["evidence_id"],),
    )
    assert store.purge_expired(pg_conn) == 1
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM host_evidence_submissions WHERE id=%s",
        (saved["evidence_id"],),
    ).fetchone()["n"] == 0


def test_lite_evidence_monthly_limit_with_retries_and_deletions(pg_conn, org_id, member_id):
    """100 new requests per month; retries don't charge; deletion does not reset quota."""
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    project = seed_project(pg_conn, org_id, "Lite Project")
    assert create_lite_plan(pg_conn, org_id)
    first_request = str(uuid4())
    first = _submit(pg_conn, org_id, member_id, project, first_request)
    assert first["saved"] and not first["duplicate"]
    again = _submit(pg_conn, org_id, member_id, project, first_request)
    assert again["duplicate"] and again["evidence_id"] == first["evidence_id"]
    assert store.delete_private(pg_conn, org_id, member_id, first["evidence_id"])["deleted"]
    for _ in range(99):
        assert _submit(pg_conn, org_id, member_id, project)["saved"]
    exhausted = _submit(pg_conn, org_id, member_id, project)
    assert exhausted["upgrade_required"] and "limit" in exhausted["error"].lower()
    usage = pg_conn.execute(
        "SELECT submission_count FROM lite_evidence_monthly_usage "
        "WHERE org_id=%s AND month_start=date_trunc('month', now())::date",
        (org_id,),
    ).fetchone()
    assert usage["submission_count"] == 100
    # Purge an old/deleted record: evidence retention must never reset a
    # calendar-month quota, even when the original content no longer exists.
    pg_conn.execute(
        "UPDATE host_evidence_submissions SET expires_at=now()-interval '1 day' "
        "WHERE id=%s", (first["evidence_id"],),
    )
    assert store.purge_expired(pg_conn) == 1
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM host_evidence_submissions WHERE org_id=%s", (org_id,)
    ).fetchone()["n"] == 99
    assert pg_conn.execute(
        "SELECT submission_count FROM lite_evidence_monthly_usage "
        "WHERE org_id=%s AND month_start=date_trunc('month', now())::date",
        (org_id,),
    ).fetchone()["submission_count"] == 100
    assert _submit(pg_conn, org_id, member_id, project)["upgrade_required"]


def test_host_evidence_quota_rechecked_after_team_downgrade(pg_conn, org_id, member_id):
    """Existing Team notes are preserved; only new Lite submissions draw Lite quota."""
    from pmo_agents.billing.lite_store import create_lite_plan
    project = seed_project(pg_conn, org_id, "Downgrade")
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,),
    )
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute(
        "UPDATE org_account_plans SET plan='team' WHERE org_id=%s", (org_id,),
    )
    team_note = _submit(pg_conn, org_id, member_id, project)
    assert team_note["saved"]
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM lite_evidence_monthly_usage WHERE org_id=%s", (org_id,),
    ).fetchone()["n"] == 0

    pg_conn.execute(
        "UPDATE org_account_plans SET plan='free_individual' WHERE org_id=%s", (org_id,),
    )
    lite_note = _submit(pg_conn, org_id, member_id, project)
    assert lite_note["saved"]
    assert pg_conn.execute(
        "SELECT submission_count FROM lite_evidence_monthly_usage "
        "WHERE org_id=%s AND month_start=date_trunc('month', now())::date",
        (org_id,),
    ).fetchone()["submission_count"] == 1
    assert {r["evidence_id"] for r in store.list_private(
        pg_conn, org_id, member_id,
    )["items"]} == {team_note["evidence_id"], lite_note["evidence_id"]}


def test_lite_notes_go_into_the_project_memory_and_leave_it_when_deleted(pg_conn, org_id, member_id):
    """A Lite account is one person: what their Claude saves becomes source evidence the review reads."""
    from pmo_agents.billing.lite_store import create_lite_plan
    from pmo_agents.historical_evidence import retrieve
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    project = seed_project(pg_conn, org_id, "Lite Memory Project")
    assert create_lite_plan(pg_conn, org_id)
    saved = _submit(pg_conn, org_id, member_id, project, observation="Vendor moved the API launch to Dec 4.")
    assert saved["saved"] and saved["in_project_memory"]
    row = pg_conn.execute("SELECT id, source, body, author, occurred_at FROM inbox_messages WHERE org_id=%s "
                          "AND external_source=%s AND external_id=%s",
                          (org_id, store.MEMORY_SOURCE, saved["evidence_id"])).fetchone()
    assert row["source"] == "chat" and "Dec 4" in row["body"]
    # The label reads "Slack (saved by Claude)" and the date is when the update was written, not when Claude saved it.
    assert row["author"] == "Slack (saved by Claude)"
    assert row["occurred_at"].date().isoformat() == "2026-11-10"
    assert pg_conn.execute("SELECT 1 FROM project_evidence_links WHERE project_id=%s AND inbox_message_id=%s",
                           (project, row["id"])).fetchone()
    assert any(str(e["id"]) == str(row["id"]) for e in retrieve(pg_conn, org_id, member_id, max_messages=50,
                                                                max_chars=50000))
    assert store.delete_private(pg_conn, org_id, member_id, saved["evidence_id"])["deleted"]
    assert pg_conn.execute("SELECT 1 FROM inbox_messages WHERE id=%s", (row["id"],)).fetchone() is None


def test_team_notes_become_the_persons_own_source_in_the_project_memory(pg_conn, org_id, member_id):
    from pmo_agents.historical_evidence import retrieve
    project = seed_project(pg_conn, org_id, "Team Project")
    saved = _submit(pg_conn, org_id, member_id, project, provider="gmail")
    assert saved["saved"] and saved["in_project_memory"] and "Only you can read it" in saved["note"]
    row = pg_conn.execute("SELECT id, source, is_personal, owner_user_id FROM inbox_messages WHERE org_id=%s "
                          "AND external_source=%s AND external_id=%s",
                          (org_id, store.MEMORY_SOURCE, saved["evidence_id"])).fetchone()
    assert row["is_personal"] and str(row["owner_user_id"]) == member_id
    assert row["source"] == "email"
    other = str(pg_conn.execute(
        "INSERT INTO users (email,password_hash) VALUES ('teammate-reader@example.com','x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id,org_id) VALUES (%s,%s)", (other, org_id))
    ids = lambda who: {str(e["id"]) for e in retrieve(pg_conn, org_id, who, max_messages=50, max_chars=50000)}
    assert str(row["id"]) in ids(member_id)
    assert str(row["id"]) not in ids(other) and str(row["id"]) not in ids("org")
    assert store.delete_private(pg_conn, org_id, member_id, saved["evidence_id"])["deleted"]
    assert pg_conn.execute("SELECT 1 FROM inbox_messages WHERE id=%s", (row["id"],)).fetchone() is None


def test_a_team_note_from_chat_never_shares_automatically(pg_conn, org_id, member_id):
    from pmo_agents import leader_sharing
    project = seed_project(pg_conn, org_id, "Chat Project")
    saved = _submit(pg_conn, org_id, member_id, project, provider="slack")
    mid = str(pg_conn.execute("SELECT id FROM inbox_messages WHERE org_id=%s AND external_id=%s",
                              (org_id, saved["evidence_id"])).fetchone()["id"])
    leader_sharing.set_preference(pg_conn, org_id, member_id, "email", "auto")
    assert leader_sharing.shared_messages(pg_conn, org_id, [mid]) == set()
    # The person can explicitly share the takeaway.
    leader_sharing.decide(pg_conn, org_id, member_id, message_ids=[mid], share=True)
    assert leader_sharing.shared_messages(pg_conn, org_id, [mid]) == {mid}
    sensitive = _submit(pg_conn, org_id, member_id, project, observation="The schedule changed after a medical leave.")
    sensitive_mid = str(pg_conn.execute("SELECT id FROM inbox_messages WHERE org_id=%s AND external_id=%s",
                                        (org_id, sensitive["evidence_id"])).fetchone()["id"])
    leader_sharing.decide(pg_conn, org_id, member_id, message_ids=[sensitive_mid], share=True)
    assert leader_sharing.shared_messages(pg_conn, org_id, [sensitive_mid]) == set()


def test_source_health_counts_what_claude_saved_when_no_tool_is_connected_in_ondatrace(pg_conn, org_id, member_id):
    from pmo_agents import mcp_source_health
    project = seed_project(pg_conn, org_id, "Health Project")
    before = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert "No updates have been saved yet" in before["warning"]
    _submit(pg_conn, org_id, member_id, project)
    after = mcp_source_health.source_health(pg_conn, org_id, member_id)
    assert "1 update your Claude saved" in after["warning"] and after["evidence_complete"] is False


def test_a_tool_named_freely_is_labelled_on_the_evidence(pg_conn, org_id, member_id):
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    project = seed_project(pg_conn, org_id, "Named Tool Project")
    assert create_lite_plan(pg_conn, org_id)
    saved = _submit(pg_conn, org_id, member_id, project, provider="Asana", observation="Review task slipped a week.")
    assert saved["saved"]
    row = pg_conn.execute("SELECT author FROM inbox_messages WHERE org_id=%s AND external_id=%s",
                          (org_id, saved["evidence_id"])).fetchone()
    assert row["author"] == "Asana (saved by Claude)"
    gmail = _submit(pg_conn, org_id, member_id, project, provider="Gmail", observation="Vendor emailed a new date.")
    assert pg_conn.execute("SELECT author FROM inbox_messages WHERE org_id=%s AND external_id=%s",
                           (org_id, gmail["evidence_id"])).fetchone()["author"] == "Google (saved by Claude)"


def test_an_expired_note_takes_its_project_memory_copy_with_it(pg_conn, org_id, member_id):
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    project = seed_project(pg_conn, org_id, "Expiry Project")
    assert create_lite_plan(pg_conn, org_id)
    saved = _submit(pg_conn, org_id, member_id, project, observation="Vendor moved the launch.")
    count = lambda: pg_conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id=%s AND external_source=%s",
                                    (org_id, store.MEMORY_SOURCE)).fetchone()["n"]
    assert count() == 1
    store.purge_expired(pg_conn)
    assert count() == 1                      # not expired yet
    pg_conn.execute("UPDATE host_evidence_submissions SET expires_at = now() - interval '1 day' WHERE id=%s",
                    (saved["evidence_id"],))
    from pmo_agents.historical_evidence import retrieve
    assert not retrieve(pg_conn, org_id, member_id, max_messages=50, max_chars=50000)
    assert store.purge_expired(pg_conn) == 1
    assert count() == 0

def test_old_lite_memory_stays_private_when_the_account_adds_a_teammate(pg_conn, org_id, member_id):
    from pathlib import Path
    from pmo_agents.billing.lite_store import create_lite_plan
    from pmo_agents.source_access import message_readers

    project = seed_project(pg_conn, org_id, "Launch")
    pg_conn.execute("UPDATE orgs SET billing_exempt=false WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    saved = _submit(pg_conn, org_id, member_id, project)
    # Recreate a source copy as written by the previous Lite release, upgrade, then apply the data repair.
    mid = pg_conn.execute("UPDATE inbox_messages SET is_personal=false, owner_user_id=NULL "
                          "WHERE org_id=%s AND external_id=%s RETURNING id",
                          (org_id, saved["evidence_id"])).fetchone()["id"]
    pg_conn.execute("UPDATE org_account_plans SET plan='team' WHERE org_id=%s", (org_id,))
    new_member = pg_conn.execute("INSERT INTO users (email,password_hash) VALUES ('late-member@example.test','x') "
                                 "RETURNING id").fetchone()["id"]
    pg_conn.execute("INSERT INTO user_orgs (org_id,user_id) VALUES (%s,%s)", (org_id, new_member))
    migration = Path(__file__).resolve().parents[1] / "db/migrations/197_personal_host_memory.sql"
    pg_conn.execute(migration.read_text())
    assert message_readers(pg_conn, org_id, [str(mid)])[str(mid)] == {member_id}
