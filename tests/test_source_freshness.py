"""A quiet source and a broken one never look the same (pmo_agents/source_freshness.py)."""

import json
from datetime import datetime, timedelta, timezone

from pmo_agents import source_freshness

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)


def _run(conn, org_id, key, status, minutes_ago, result=None, job="connector_sync", error=None):
    at = NOW - timedelta(minutes=minutes_ago)
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error, result) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
        (job, key, org_id, status, at, at, error, json.dumps(result or {})),
    )


def test_each_state(pg_conn, org_id):
    quiet, busy, broken, revoked, stopped, new = "c-quiet", "c-busy", "c-broken", "c-revoked", "c-stopped", "c-new"
    _run(pg_conn, org_id, quiet, "succeeded", 10, {"tasks_created": 0, "tasks_updated": 0})
    _run(pg_conn, org_id, busy, "succeeded", 5, {"messages_created": 3}, job="connector_sync_triggered")
    _run(pg_conn, org_id, broken, "succeeded", 300, {"pulled": 1}, job="email_pull")
    _run(pg_conn, org_id, broken, "failed", 20, job="email_pull", error="HTTP 500 from provider")
    _run(pg_conn, org_id, revoked, "succeeded", 30, {"status": "reauth_required"}, job="calendar_pull")
    _run(pg_conn, org_id, stopped, "succeeded", 600, {"pulled": 0}, job="email_pull")
    _run(pg_conn, org_id, quiet, "succeeded", 1, {"skipped": "llm_cap"})  # a skipped run isn't a check

    f = source_freshness.freshness(pg_conn, org_id, [quiet, busy, broken, revoked, stopped, new], now=NOW)

    assert (f[quiet]["state"], f[quiet]["new_items"]) == ("ok", 0)
    assert f[quiet]["last_success_at"] == NOW - timedelta(minutes=10)
    assert (f[busy]["state"], f[busy]["new_items"]) == ("ok", 3)
    assert f[broken]["state"] == "failing" and f[broken]["last_success_at"] == NOW - timedelta(minutes=300)
    assert "HTTP 500" in f[broken]["error"]
    assert f[revoked]["state"] == "reconnect" and f[revoked]["last_success_at"] is None
    assert f[stopped]["state"] == "stale"
    assert f[new]["state"] == "never"


def test_automation_off_says_so(pg_conn, org_id):
    _run(pg_conn, org_id, "c1", "succeeded", 10, {"pulled": 0}, job="email_pull")
    f = source_freshness.freshness(pg_conn, org_id, ["c1", "c2"], automation_enabled=False, now=NOW)
    assert f["c1"]["state"] == "off" and f["c2"]["state"] == "off"


def test_another_orgs_runs_never_count(pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    _run(pg_conn, other, "c1", "succeeded", 5, {"pulled": 2}, job="email_pull")
    assert source_freshness.freshness(pg_conn, org_id, ["c1"], now=NOW)["c1"]["state"] == "never"


def test_worst_picks_what_needs_a_person():
    ok, failing = {"state": "ok"}, {"state": "failing"}
    assert source_freshness.worst([ok, failing, {"state": "never"}]) is failing
    assert source_freshness.worst([]) is None



def test_failures_in_a_row_are_counted_since_the_last_good_check(pg_conn, org_id):
    _run(pg_conn, org_id, "c1", "succeeded", 600, {"tasks_created": 1})
    for minutes_ago in (120, 90, 60, 30):
        _run(pg_conn, org_id, "c1", "failed", minutes_ago, error="HTTP 401 token expired")
    _run(pg_conn, org_id, "c2", "succeeded", 10, {"tasks_created": 0})
    f = source_freshness.freshness(pg_conn, org_id, ["c1", "c2", "c3"], now=NOW)
    assert (f["c1"]["state"], f["c1"]["consecutive_failures"]) == ("failing", 4)
    assert f["c2"]["consecutive_failures"] == 0 and f["c3"]["consecutive_failures"] == 0


def test_a_good_check_resets_the_count(pg_conn, org_id):
    for minutes_ago in (300, 240, 180):
        _run(pg_conn, org_id, "c1", "failed", minutes_ago, error="boom")
    _run(pg_conn, org_id, "c1", "succeeded", 120, {"tasks_created": 0})
    _run(pg_conn, org_id, "c1", "failed", 10, error="boom")
    assert source_freshness.freshness(pg_conn, org_id, ["c1"], now=NOW)["c1"]["consecutive_failures"] == 1


def _user(conn, email):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])


def test_personal_sources_of_someone_in_several_organizations_are_paused_not_merely_late(pg_conn, org_id):
    """The scheduled pulls skip a person in several organizations (worker/jobs.py _inbox_pull_scopes). Their mail
    used to read as "stale" or "not checked yet"; it now says nothing is reading it."""
    person, solo = _user(pg_conn, "two-orgs@example.com"), _user(pg_conn, "one-org@example.com")
    second = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Second', true) RETURNING id").fetchone()["id"])
    for user, org in ((person, org_id), (person, second), (solo, org_id)):
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org))
    mail = str(pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'microsoft', 'x') "
                               "RETURNING id", (person,)).fetchone()["id"])
    cal = str(pg_conn.execute("INSERT INTO user_calendar_connections (user_id, provider, access_token) VALUES (%s, 'microsoft', 'x') "
                              "RETURNING id", (person,)).fetchone()["id"])
    solo_mail = str(pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') "
                                    "RETURNING id", (solo,)).fetchone()["id"])
    _run(pg_conn, org_id, mail, "succeeded", 1800, {"pulled": 2}, job="email_pull")
    _run(pg_conn, org_id, solo_mail, "succeeded", 1800, {"pulled": 2}, job="email_pull")

    f = source_freshness.mark_paused_personal(
        pg_conn, source_freshness.freshness(pg_conn, org_id, [mail, cal, solo_mail, "c-connector"], now=NOW))
    assert f[mail]["state"] == "paused" and f[mail]["last_success_at"] == NOW - timedelta(minutes=1800)
    assert f[cal]["state"] == "paused"
    assert f[solo_mail]["state"] == "stale"            # one organization: really late, not paused
    assert f["c-connector"]["state"] == "never"        # non-personal keys pass through
    assert source_freshness.worst([f[solo_mail], f[mail]])["state"] == "paused"


def test_the_paused_rule_matches_the_worker_scheduling_rule(pg_conn, org_id):
    """If these ever disagree, a source would be shown as paused while it is read, or late while nothing reads it."""
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.worker.jobs import _email_pull_scopes
    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))
    grant_entitlement(pg_conn, org_id, "project_signals")
    person = _user(pg_conn, "rule@example.com")
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (person, org_id))
    mail = str(pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') "
                               "RETURNING id", (person,)).fetchone()["id"])
    scheduled = lambda: mail in {s.key for s in _email_pull_scopes(pg_conn)}
    paused = lambda: mail in source_freshness.paused_personal_connections(pg_conn, [mail])

    one_org = (scheduled(), paused())
    second = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot, automation_enabled) VALUES ('Second', true, true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (person, second))
    assert one_org == (True, False)
    assert (scheduled(), paused()) == (False, True)


def _two_org_person_with_mail(conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    person = _user(conn, "chooser@example.com")
    second = str(conn.execute("INSERT INTO orgs (name, is_pilot, automation_enabled) VALUES ('Second Org', true, true) "
                              "RETURNING id").fetchone()["id"])
    conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))
    for org in (org_id, second):
        grant_entitlement(conn, org, "project_signals")
        conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (person, org))
    mail = str(conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') "
                            "RETURNING id", (person,)).fetchone()["id"])
    return person, second, mail


def test_choosing_an_organization_reads_a_multi_org_persons_mail_into_exactly_that_one(pg_conn, org_id):
    from pmo_agents import personal_source_orgs
    from pmo_agents.worker.jobs import _email_pull_scopes
    person, second, mail = _two_org_person_with_mail(pg_conn, org_id)
    scopes = lambda: [(s.key, s.org_id) for s in _email_pull_scopes(pg_conn) if s.key == mail]
    assert scopes() == []

    personal_source_orgs.choose(pg_conn, "email", mail, person, second)
    assert scopes() == [(mail, second)]
    assert source_freshness.paused_personal_connections(pg_conn, [mail]) == set()
    here = source_freshness.mark_paused_personal(pg_conn, source_freshness.freshness(pg_conn, org_id, [mail], now=NOW), org_id)
    there = source_freshness.mark_paused_personal(pg_conn, source_freshness.freshness(pg_conn, second, [mail], now=NOW), second)
    assert (here[mail]["state"], here[mail]["reads_into"]) == ("elsewhere", "Second Org")
    assert there[mail]["state"] == "never"            # read here; no check has run yet

    personal_source_orgs.choose(pg_conn, "email", mail, person, org_id)   # change of mind: one row, new org
    assert scopes() == [(mail, org_id)]

    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (person, org_id))
    assert scopes() == [(mail, second)]                # now in one org again: read there automatically


def test_a_choice_for_an_organization_the_person_left_is_ignored(pg_conn, org_id):
    from pmo_agents import personal_source_orgs
    from pmo_agents.worker.jobs import _email_pull_scopes
    person, _second, mail = _two_org_person_with_mail(pg_conn, org_id)
    third = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Third', true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (person, third))
    personal_source_orgs.choose(pg_conn, "email", mail, person, third)
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (person, third))
    assert [s for s in _email_pull_scopes(pg_conn) if s.key == mail] == []
    assert source_freshness.paused_personal_connections(pg_conn, [mail]) == {mail}


def test_only_the_owner_can_choose_and_only_an_organization_they_belong_to(pg_conn, org_id):
    import pytest

    from pmo_agents import personal_source_orgs
    person, _second, mail = _two_org_person_with_mail(pg_conn, org_id)
    stranger = _user(pg_conn, "stranger@example.com")
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (stranger, org_id))
    outside = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Outside', true) RETURNING id").fetchone()["id"])
    with pytest.raises(PermissionError):
        personal_source_orgs.choose(pg_conn, "email", mail, stranger, org_id)
    with pytest.raises(PermissionError):
        personal_source_orgs.choose(pg_conn, "email", mail, person, outside)
    assert pg_conn.execute("SELECT count(*) n FROM personal_source_orgs").fetchone()["n"] == 0
