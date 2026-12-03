"""MCP-03 audit trail, MCP-04 shared limits and the named-customer rollout (MCP-05):
pmo_agents/mcp_audit.py, mcp_quota.py, mcp_rollout.py and how mcp_server.py applies them."""
import asyncio
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from pmo_agents import mcp_audit, mcp_quota, mcp_rollout, mcp_server
from pmo_agents.config import settings
from pmo_agents.mcp_server import build_server

SECRET = "CONFIDENTIAL-ROLLOUT-PLAN-7731"


@pytest.fixture
def make_server(pg_conn):
    @contextmanager
    def connect():
        yield pg_conn

    def make(org, member, *, scopes=("read", "suggest"), grant=None):
        return build_server(connect=connect, identity=lambda: (org, member, frozenset(scopes)),
                            grant_of=lambda: grant)
    return make


@pytest.fixture
def grant_id(pg_conn, org_id, member_id) -> str:
    pg_conn.execute("INSERT INTO mcp_clients (client_id, client_info) VALUES ('c1', %s::jsonb)",
                    (json.dumps({"client_name": "Test Assistant", "redirect_uris": ["http://localhost/cb"]}),))
    return str(pg_conn.execute(
        "INSERT INTO mcp_grants (client_id, user_id, org_id, scopes) VALUES ('c1', %s, %s, %s) RETURNING id",
        (member_id, org_id, ["read", "suggest"])).fetchone()["id"])


def call(server, tool, arguments=None):
    try:
        result = asyncio.run(server.call_tool(tool, arguments or {}))
    except Exception as exc:  # a tool that raises surfaces as an error to the caller
        return {"raised": type(exc).__name__}
    return json.loads(result.content[0].text)


def events(pg_conn, **where):
    sql = "SELECT * FROM mcp_audit_events"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = %s" for k in where)
    return pg_conn.execute(sql + " ORDER BY id", list(where.values())).fetchall()


# --- MCP-03: audit trail ------------------------------------------------------------------------------

def test_a_successful_call_is_traced_to_grant_person_and_org_without_its_content(pg_conn, org_id, member_id, grant_id, make_server):
    server = make_server(org_id, member_id, grant=grant_id)
    assert call(server, "add_signal", {"text": SECRET})["added"]

    (event,) = events(pg_conn)
    assert (str(event["grant_id"]), str(event["user_id"]), str(event["org_id"])) == (grant_id, member_id, org_id)
    assert event["tool"] == "add_signal" and event["outcome"] == "success" and event["latency_ms"] >= 0
    assert uuid.UUID(str(event["request_id"])) and len(event["args_hash"]) == 64
    everything = pg_conn.execute("SELECT row_to_json(e)::text AS t FROM mcp_audit_events e").fetchone()["t"]
    assert SECRET not in everything and "added" not in everything


def test_argument_hashes_match_for_identical_calls_and_differ_otherwise():
    first = mcp_audit.args_hash("add_signal", {"text": "a", "source": "other"})
    assert first == mcp_audit.args_hash("add_signal", {"source": "other", "text": "a"})
    assert first != mcp_audit.args_hash("add_signal", {"text": "b", "source": "other"})
    assert first != mcp_audit.args_hash("rate_item", {"text": "a", "source": "other"})


def test_a_rejected_call_is_recorded_and_a_repeat_is_marked_as_a_retry(pg_conn, org_id, member_id, make_server):
    server = make_server(org_id, member_id)
    assert "error" in call(server, "add_signal", {"text": ""})
    assert "error" in call(server, "add_signal", {"text": ""})

    first, second = events(pg_conn)
    assert first["outcome"] == second["outcome"] == "rejected" and first["error_category"] == "invalid_request"
    assert (first["is_retry"], second["is_retry"]) == (False, True)


def test_a_read_only_grant_denied_a_suggestion_is_recorded_against_its_grant(pg_conn, org_id, member_id, grant_id, make_server):
    server = make_server(org_id, member_id, scopes=("read",), grant=grant_id)
    assert "read only" in call(server, "add_signal", {"text": SECRET})["error"]

    (event,) = events(pg_conn)
    assert event["outcome"] == "denied" and event["error_category"] == "read_only_grant"
    assert str(event["grant_id"]) == grant_id


def test_a_call_that_is_not_signed_in_is_recorded_without_a_person(pg_conn, org_id, make_server):
    def nobody():
        raise mcp_server.NotAllowed("Sign in to Ondatrace first.")

    @contextmanager
    def connect():
        yield pg_conn
    server = build_server(connect=connect, identity=nobody)
    assert "Sign in" in call(server, "list_projects")["error"]
    (event,) = events(pg_conn)
    assert event["outcome"] == "denied" and event["user_id"] is None and event["org_id"] is None


def test_a_tool_that_blows_up_is_recorded_as_failed(pg_conn, org_id, member_id, make_server, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("database fell over")
    monkeypatch.setattr(mcp_server, "add_signal", boom)
    call(make_server(org_id, member_id), "add_signal", {"text": SECRET})

    (event,) = events(pg_conn)
    assert event["outcome"] == "failed" and event["error_category"] == "RuntimeError"
    assert "database fell over" not in str(dict(event))


def test_a_proposal_is_linked_to_its_audit_event(pg_conn, org_id, member_id, make_server):
    project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, 'Alpha', 'finalized', '2027-04-01') RETURNING id", (org_id,)).fetchone()["id"])
    out = call(make_server(org_id, member_id), "propose_change", {
        "project": project, "field": "target_completion_date", "new_value": "2027-05-15", "reason": "Vendor validation slipped."})
    assert "proposal_id" in out, out
    (event,) = events(pg_conn)
    assert str(event["proposal_id"]) == out["proposal_id"]


def test_audit_events_are_append_only_but_survive_their_grant_and_person(pg_conn, org_id, member_id, grant_id, make_server):
    call(make_server(org_id, member_id, grant=grant_id), "list_projects")
    with pytest.raises(psycopg.Error):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE mcp_audit_events SET outcome = 'denied'")
    with pytest.raises(psycopg.Error):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE mcp_audit_events SET user_id = %s", (str(uuid.uuid4()),))

    pg_conn.execute("DELETE FROM mcp_grants WHERE id = %s", (grant_id,))
    (event,) = events(pg_conn)
    assert event["grant_id"] is None and str(event["user_id"]) == member_id  # the event stays, the grant link goes


def test_erasing_a_person_removes_their_events_and_nobody_elses(pg_conn, org_id, member_id, make_server):
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('o@example.com', 'x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (other, org_id))
    call(make_server(org_id, member_id), "list_projects")
    call(make_server(org_id, other), "list_projects")

    assert mcp_audit.erase_person(pg_conn, member_id) == 1
    assert [str(e["user_id"]) for e in events(pg_conn)] == [other]


def test_one_organization_never_lists_anothers_events(pg_conn, org_id, member_id, make_server):
    other_org = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    call(make_server(org_id, member_id), "list_projects")
    mcp_audit.record(pg_conn, request_id=str(uuid.uuid4()), transport="http", tool="list_projects", outcome="success",
                     latency_ms=1, org_id=other_org, user_id=member_id)

    mine = mcp_audit.list_events(pg_conn, org_id=org_id)
    assert {str(e["org_id"]) for e in mine} == {org_id}
    assert all("args_hash" in e and len(e["args_hash"] or "") <= 12 for e in mine)  # only a short fingerprint is shown


def test_old_events_are_pruned_and_recent_ones_kept(pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_audit_retention_days", 30)
    for age in (45, 5):
        pg_conn.execute(
            "INSERT INTO mcp_audit_events (request_id, transport, org_id, user_id, tool, outcome, latency_ms, occurred_at) "
            "VALUES (%s, 'http', %s, %s, 'list_projects', 'success', 1, now() - make_interval(days => %s))",
            (str(uuid.uuid4()), org_id, member_id, age))
    assert mcp_audit.prune(pg_conn) == 1
    assert len(events(pg_conn)) == 1


# --- MCP-04: shared limits -------------------------------------------------------------------------------

def test_the_hourly_write_limit_is_shared_by_every_server_instance(pg_conn, org_id, member_id, make_server, monkeypatch):
    monkeypatch.setattr(mcp_server, "WRITES_PER_HOUR", 2)
    one, two = make_server(org_id, member_id), make_server(org_id, member_id)  # two instances, one database
    assert call(one, "add_signal", {"text": "a"})["added"]
    assert call(two, "add_signal", {"text": "b"})["added"]

    limited = call(one, "add_signal", {"text": "c"})
    assert "2 changes per hour" in limited["error"] and 0 < limited["retry_after_seconds"] <= 3600
    (*_, last) = events(pg_conn)
    assert last["outcome"] == "rate_limited" and last["quota_rule"] == "user_writes_hour"
    assert pg_conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchone()["n"] == 2


def test_a_rejected_call_never_reaches_the_tool(pg_conn, org_id, member_id, make_server, monkeypatch):
    monkeypatch.setattr(mcp_server, "WRITES_PER_HOUR", 0)
    calls = []
    monkeypatch.setattr(mcp_server, "add_signal", lambda *a, **k: calls.append(a) or {"added": True})
    assert "error" in call(make_server(org_id, member_id), "add_signal", {"text": "a"})
    assert calls == []


def test_reconnecting_does_not_reset_a_persons_budget_and_people_do_not_share_one(pg_conn, org_id, member_id):
    other = str(uuid.uuid4())
    for grant in ("grant-a", "grant-b", "grant-c"):  # three "reconnects": new tokens, same person
        assert mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=grant, tool="t", kind="write",
                                writes_per_hour=3).allowed
    blocked = mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id="grant-d", tool="t", kind="write",
                               writes_per_hour=3)
    assert not blocked.allowed and blocked.rule == "user_writes_hour"
    assert mcp_quota.charge(pg_conn, user_id=other, org_id=org_id, grant_id="grant-e", tool="t", kind="write",
                            writes_per_hour=3).allowed


def test_usage_warns_at_eighty_percent_before_cutting_off(pg_conn, org_id, member_id):
    results = [mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None, tool="t", kind="write",
                                writes_per_hour=5) for _ in range(6)]
    assert [r.allowed for r in results] == [True] * 5 + [False]
    assert [bool(r.warning) for r in results[:5]] == [False, False, False, True, True]
    assert "4 of 5" in results[3].warning and results[5].retry_after_seconds >= 1


def test_each_suggest_tool_has_its_own_hourly_budget(pg_conn, org_id, member_id):
    decisions = [mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None, tool="create_support_case",
                                  kind="write") for _ in range(6)]
    assert [d.allowed for d in decisions] == [True] * 5 + [False]
    assert decisions[5].rule == "tool_create_support_case_hour"


def test_reads_have_their_own_generous_cap_and_do_not_use_the_write_budget(pg_conn, org_id, member_id):
    for _ in range(60):
        assert mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None, tool="list_projects", kind="read").allowed
    assert not mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None, tool="list_projects", kind="read").allowed
    assert mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None, tool="add_signal", kind="write").allowed


def test_limits_can_be_switched_off_for_a_deployment_that_wants_none(pg_conn, org_id, member_id, make_server, monkeypatch):
    monkeypatch.setattr(settings, "mcp_quota_enabled", False)
    monkeypatch.setattr(mcp_server, "WRITES_PER_HOUR", 1)
    server = make_server(org_id, member_id)
    assert all(call(server, "add_signal", {"text": t}).get("added") for t in ("a", "b", "c"))


def test_parallel_workers_cannot_exceed_a_cap():
    """Real, separate connections racing for the same budget: exactly the cap gets through."""
    user, org = str(uuid.uuid4()), str(uuid.uuid4())
    verdicts, errors = [], []
    barrier = threading.Barrier(16)

    def worker():
        try:
            with psycopg.connect(settings.test_database_url, row_factory=dict_row) as conn:
                barrier.wait(timeout=20)
                verdicts.append(mcp_quota.charge(conn, user_id=user, org_id=org, grant_id=None, tool="t", kind="write",
                                                 writes_per_hour=5).allowed)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker) for _ in range(16)]
        [t.start() for t in threads]
        [t.join(timeout=60) for t in threads]
        assert not errors and len(verdicts) == 16
        assert sum(verdicts) == 5
    finally:
        with psycopg.connect(settings.test_database_url) as conn:
            conn.execute("DELETE FROM mcp_quota_counters WHERE subject IN (%s, %s, %s)",
                         (f"user:{org}:{user}", f"org:{org}", f"grant:{org}:{user}"))


def test_an_identical_suggestion_repeated_after_a_dropped_connection_is_not_applied_twice(pg_conn, org_id, member_id, make_server):
    server = make_server(org_id, member_id)
    assert call(server, "add_signal", {"text": SECRET})["added"]
    again = call(server, "add_signal", {"text": SECRET})
    assert again["duplicate"] and "added" not in again

    assert pg_conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchone()["n"] == 1
    assert [e["outcome"] for e in events(pg_conn)] == ["success", "replayed"]
    assert call(server, "add_signal", {"text": SECRET + " (changed)"})["added"]  # different content still goes through


# --- MCP-05: named-customer rollout ------------------------------------------------------------------------

@pytest.fixture
def paused(monkeypatch):
    monkeypatch.setattr(settings, "pilot_paused_features", ["mcp"])


def test_while_paused_only_a_named_customer_is_enabled(pg_conn, org_id, paused):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    assert not mcp_rollout.org_allowed(pg_conn, org_id) and not mcp_rollout.any_active(pg_conn)

    mcp_rollout.enable_org(pg_conn, org_id, "ops@ondatrace.com", note="pilot")
    assert mcp_rollout.org_allowed(pg_conn, org_id) and not mcp_rollout.org_allowed(pg_conn, other)
    assert mcp_rollout.any_active(pg_conn)


def test_when_the_pilot_switch_is_off_everyone_is_allowed_and_rows_are_ignored(pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    assert mcp_rollout.org_allowed(pg_conn, org_id)
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read", "suggest"]) == ["read", "suggest"]


def test_suggestions_are_a_separate_decision_for_each_customer(pg_conn, org_id, paused):
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read", "suggest"]) == ["read"]
    mcp_rollout.enable_org(pg_conn, org_id, "ops", allow_suggest=True)
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read", "suggest"]) == ["read", "suggest"]
    assert mcp_rollout.permitted_scopes(pg_conn, str(uuid.uuid4()), ["read"]) == []


def test_switching_a_customer_off_or_letting_it_expire_closes_it(pg_conn, org_id, paused):
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    assert mcp_rollout.disable_org(pg_conn, org_id, "ops", reason="incident")
    assert not mcp_rollout.org_allowed(pg_conn, org_id)
    assert not mcp_rollout.disable_org(pg_conn, org_id, "ops")  # already off

    mcp_rollout.enable_org(pg_conn, org_id, "ops", expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    assert not mcp_rollout.org_allowed(pg_conn, org_id)
    mcp_rollout.enable_org(pg_conn, org_id, "ops", expires_at=datetime.now(timezone.utc) + timedelta(days=7))
    assert mcp_rollout.org_allowed(pg_conn, org_id)


def test_a_customer_can_be_limited_to_designated_people(pg_conn, org_id, member_id, paused):
    colleague = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('c@example.com', 'x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (colleague, org_id))
    mcp_rollout.enable_org(pg_conn, org_id, "ops", allowed_user_ids=[member_id])

    assert mcp_rollout.org_allowed(pg_conn, org_id, member_id)
    assert not mcp_rollout.org_allowed(pg_conn, org_id, colleague)
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read"], colleague) == []
    assert [str(o["id"]) for o in mcp_rollout.allowed_orgs_for_user(pg_conn, member_id)] == [org_id]
    assert mcp_rollout.allowed_orgs_for_user(pg_conn, colleague) == []

    with pytest.raises(ValueError):
        mcp_rollout.enable_org(pg_conn, org_id, "ops", allowed_user_ids=[str(uuid.uuid4())])  # not a member
    with pytest.raises(ValueError):
        mcp_rollout.enable_org(pg_conn, org_id, "ops", allowed_user_ids=[])


def test_changes_need_a_named_actor_and_a_real_organization_and_are_logged(pg_conn, org_id, paused):
    with pytest.raises(ValueError):
        mcp_rollout.enable_org(pg_conn, org_id, " ")
    with pytest.raises(ValueError):
        mcp_rollout.enable_org(pg_conn, str(uuid.uuid4()), "ops")
    mcp_rollout.enable_org(pg_conn, org_id, "ops@ondatrace.com", note="cohort 1")
    mcp_rollout.disable_org(pg_conn, org_id, "ops@ondatrace.com", reason="done")
    log = mcp_rollout.history(pg_conn, org_id)
    assert [(h["action"], h["actor"]) for h in log] == [("disable", "ops@ondatrace.com"), ("enable", "ops@ondatrace.com")]


def test_turning_a_customer_off_can_also_end_every_connection(pg_conn, org_id, grant_id, paused):
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    mcp_rollout.disable_org(pg_conn, org_id, "ops", revoke_grants=True)
    assert pg_conn.execute("SELECT revoked_at FROM mcp_grants WHERE id = %s", (grant_id,)).fetchone()["revoked_at"] is not None
    assert mcp_rollout.history(pg_conn, org_id)[0]["detail"]["grants_revoked"] == 1
    assert [r["org_name"] for r in mcp_rollout.list_rollout(pg_conn)] == ["Test Org"]


# --- alerting: loops, repeated refusals and failing tools reach the operators' site-health email ---------------

def _events(conn, org, user, outcome, count, minutes_ago=5):
    for _ in range(count):
        conn.execute(
            "INSERT INTO mcp_audit_events (request_id, transport, org_id, user_id, tool, outcome, latency_ms, occurred_at) "
            "VALUES (%s, 'http', %s, %s, 'add_signal', %s, 1, now() - make_interval(mins => %s))",
            (str(uuid.uuid4()), org, user, outcome, minutes_ago))


def test_loops_refusals_and_failures_are_reported_once_over_their_thresholds(pg_conn, org_id, member_id):
    assert mcp_audit.find_anomalies(pg_conn) == []
    _events(pg_conn, org_id, member_id, "rate_limited", 9)
    _events(pg_conn, org_id, member_id, "denied", 19)
    _events(pg_conn, org_id, member_id, "failed", 4)
    assert mcp_audit.find_anomalies(pg_conn) == []  # just under every threshold

    _events(pg_conn, org_id, member_id, "rate_limited", 1)
    _events(pg_conn, org_id, member_id, "failed", 1)
    first = mcp_audit.find_anomalies(pg_conn)
    assert len(first) == 2 and all("Test Org" in text for text in first)
    _events(pg_conn, org_id, member_id, "rate_limited", 5)
    assert mcp_audit.find_anomalies(pg_conn) == first  # same wording, so the alert is not re-sent every check


def test_old_trouble_and_ordinary_traffic_do_not_alert(pg_conn, org_id, member_id):
    _events(pg_conn, org_id, member_id, "failed", 50, minutes_ago=120)
    _events(pg_conn, org_id, member_id, "success", 500)
    assert mcp_audit.find_anomalies(pg_conn) == []


def test_the_site_health_job_includes_assistant_problems(pg_conn, org_id, member_id, monkeypatch):
    from types import SimpleNamespace
    from pmo_agents.worker import jobs

    _events(pg_conn, org_id, member_id, "failed", 5)
    passed = []
    monkeypatch.setattr(jobs, "check_and_alert",
                        lambda conn, email_sender=None, extra_problems=(): passed.extend(extra_problems) or {})
    jobs._run_site_health(pg_conn, None, SimpleNamespace(clock=lambda: datetime.now(timezone.utc), email_sender=None))
    assert any("Test Org" in problem and "failing" in problem for problem in passed), passed


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize("distinct", [False, True])
@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("first_fails", [False, True])
def test_concurrent_writes_keep_replay_and_pool_capacity_safe(monkeypatch, first_fails, pooled, distinct, keyed):
    """Two independent servers/connections, including a retry while the first call is still executing."""
    from concurrent.futures import ThreadPoolExecutor
    from psycopg_pool import ConnectionPool

    db_pool = ConnectionPool(settings.test_database_url, min_size=0, max_size=4,
                             kwargs={"row_factory": dict_row}, timeout=3) if pooled else None
    retries = 6 if pooled else 1
    org, user = str(uuid.uuid4()), str(uuid.uuid4())
    entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
    request_key = {"request_id": str(uuid.uuid4())} if keyed else {}
    attempts = []
    original = mcp_server.add_signal
    monkeypatch.setattr(settings, "mcp_quota_enabled", False)

    @contextmanager
    def connect():
        source = db_pool.connection() if db_pool else psycopg.connect(settings.test_database_url, row_factory=dict_row)
        with source as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            yield conn

    def blocked_signal(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Test release timed out")
            if first_fails:
                original(*args, **kwargs)
                raise RuntimeError("First request failed after writing; its savepoint must roll back")
        else:
            second_entered.set()
        return original(*args, **kwargs)

    try:
        with connect() as conn:
            conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'Concurrent replay test')", (org,))
            conn.execute("INSERT INTO users (id, email, password_hash) VALUES (%s, %s, 'x')",
                         (user, f"{user}@example.test"))
            conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org))
        monkeypatch.setattr(mcp_server, "add_signal", blocked_signal)
        servers = [build_server(org, user, connect=connect) for _ in range(retries + 1)]
        with ThreadPoolExecutor(max_workers=retries + 1) as pool:
            first = pool.submit(call, servers[0], "add_signal", {"text": SECRET, **request_key})
            assert entered.wait(10)
            competing = [pool.submit(call, server, "add_signal", {"text": SECRET + str(i) if distinct else SECRET,
                                **({"request_id": str(uuid.uuid4())} if keyed and distinct else request_key)})
                         for i, server in enumerate(servers[1:])]
            try:
                # More retries than the pool has slots must return while the holder is still executing.
                busy_results = [future.result(timeout=5) for future in competing]
                if distinct:
                    assert all(r.get("added") for r in busy_results), busy_results
                    assert second_entered.is_set()
                else:
                    assert all(r.get("retry_after_seconds") == 1 and "still running" in r.get("error", "")
                               for r in busy_results), busy_results
                    assert not second_entered.is_set()
            finally:
                release.set()
            first.result(timeout=15)
        retried = call(servers[1], "add_signal", {"text": SECRET, **request_key})
        assert retried.get("added" if first_fails else "duplicate"), retried
        with connect() as conn:
            expected = retries + 1 if distinct else 1
            assert conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org,)).fetchone()["n"] == expected
            outcomes = conn.execute("SELECT outcome FROM mcp_audit_events WHERE org_id = %s ORDER BY id", (org,)).fetchall()
            assert [e["outcome"] for e in outcomes] == (["success"] if distinct else ["rate_limited"]) * retries + (
                ["failed", "success"] if first_fails else ["success", "replayed"])
    finally:
        release.set()
        with connect() as conn:
            conn.execute("DELETE FROM orgs WHERE id = %s", (org,))
            conn.execute("DELETE FROM users WHERE id = %s", (user,))
        if db_pool:
            db_pool.close()



def test_a_persons_quota_in_one_organization_does_not_block_another(pg_conn, org_id, member_id):
    other = str(uuid.uuid4())
    for _ in range(2):
        assert mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None,
                                tool="t", kind="write", writes_per_hour=2).allowed
    assert not mcp_quota.charge(pg_conn, user_id=member_id, org_id=org_id, grant_id=None,
                                tool="t", kind="write", writes_per_hour=2).allowed
    assert mcp_quota.charge(pg_conn, user_id=member_id, org_id=other, grant_id=None,
                            tool="t", kind="write", writes_per_hour=2).allowed



def test_retry_flags_do_not_reveal_a_persons_identical_calls_in_another_org(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    digest = mcp_audit.args_hash("list_projects", {})
    for org in (org_id, other, other):
        mcp_audit.record(pg_conn, request_id=str(uuid.uuid4()), transport="http", tool="list_projects",
                         outcome="success", latency_ms=1, user_id=member_id, org_id=org, arguments_hash=digest)
    assert [event["is_retry"] for event in events(pg_conn)] == [False, False, True]



@pytest.mark.parametrize("keyed", [False, True])
def test_a_guarded_write_is_rolled_back_if_its_audit_cannot_be_saved(monkeypatch, keyed):
    request_key = {"request_id": str(uuid.uuid4())} if keyed else {}
    org, user = str(uuid.uuid4()), str(uuid.uuid4())

    @contextmanager
    def connect():
        with psycopg.connect(settings.test_database_url, row_factory=dict_row) as conn:
            yield conn

    def unavailable(*args, **kwargs):
        raise RuntimeError("Audit storage unavailable")

    try:
        with connect() as conn:
            conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'Audit failure test')", (org,))
            conn.execute("INSERT INTO users (id, email, password_hash) VALUES (%s, %s, 'x')", (user, f"{user}@example.test"))
            conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org))
        server = build_server(org, user, connect=connect)
        with monkeypatch.context() as patch:
            patch.setattr(mcp_audit, "record", unavailable)
            assert "raised" in call(server, "add_signal", {"text": SECRET, **request_key})
        with connect() as conn:
            assert conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id=%s", (org,)).fetchone()["n"] == 0
        assert call(server, "add_signal", {"text": SECRET, **request_key})["added"]
    finally:
        with connect() as conn:
            conn.execute("DELETE FROM orgs WHERE id=%s", (org,))
            conn.execute("DELETE FROM users WHERE id=%s", (user,))
            conn.execute("DELETE FROM mcp_quota_counters WHERE subject IN (%s, %s, %s)",
                         (f"user:{org}:{user}", f"org:{org}", f"grant:{org}:{user}"))


@pytest.mark.parametrize("tool,arguments", [
    ("add_signal", {"text": SECRET}),
    ("rate_item", {"item_type": "finding", "item_id": str(uuid.uuid4()), "useful": True}),
    ("schedule_review", {"item_type": "finding", "item_id": str(uuid.uuid4()), "review_on": "2027-05-01", "reason": "Check"}),
])
def test_explicit_retry_id_is_shared_across_reconnections_for_all_guarded_tools(pg_conn, org_id, member_id, make_server, monkeypatch, tool, arguments):
    writes = []
    monkeypatch.setattr(mcp_server, tool, lambda *args, **kwargs: writes.append(1) or {"saved": True})
    key = str(uuid.uuid4())
    args = {**arguments, "request_id": key}
    assert call(make_server(org_id, member_id), tool, args)['saved']
    assert call(make_server(org_id, member_id), tool, args)['duplicate']
    assert writes == [1]
    assert [str(row['request_id']) for row in events(pg_conn)] == [key, key]


def test_new_request_ids_allow_intentional_identical_updates_but_conflicting_reuse_is_refused(pg_conn, org_id, member_id, make_server):
    server = make_server(org_id, member_id)
    key = str(uuid.uuid4())
    assert call(server, 'add_signal', {'text': SECRET, 'request_id': key})['added']
    conflict = call(server, 'add_signal', {'text': SECRET + 'changed', 'request_id': key})
    assert 'different arguments' in conflict['error']
    assert call(server, 'add_signal', {'text': SECRET, 'request_id': str(uuid.uuid4())})['added']
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id=%s', (org_id,)).fetchone()['n'] == 2
    assert events(pg_conn)[1]['error_category'] == 'idempotency_conflict'


@pytest.mark.parametrize('minutes,duplicate', [(30, True), (1439, True), (1441, False)])
def test_explicit_retry_window_extends_past_legacy_guard_but_is_bounded(pg_conn, org_id, member_id, make_server, minutes, duplicate):
    key = str(uuid.uuid4())
    args = {'text': SECRET, 'source': 'other', 'author': '', 'request_id': key}
    fingerprint = mcp_audit.args_hash('add_signal', args)
    pg_conn.execute("INSERT INTO mcp_audit_events(request_id,transport,org_id,user_id,tool,args_hash,outcome,latency_ms,occurred_at) "
                    "VALUES (%s,'stdio',%s,%s,'add_signal',%s,'success',0,now()-make_interval(mins=>%s))",
                    (key, org_id, member_id, fingerprint, minutes))
    result = call(make_server(org_id, member_id), 'add_signal', args)
    assert result.get('duplicate' if duplicate else 'added') is True, result


@pytest.mark.parametrize('key', ['not-a-uuid', '123', ' '])
def test_invalid_retry_ids_are_refused_and_audited_without_a_mutation(pg_conn, org_id, member_id, make_server, key):
    assert 'must be a UUID' in call(make_server(org_id, member_id), 'add_signal', {'text': SECRET, 'request_id': key})['error']
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id=%s', (org_id,)).fetchone()['n'] == 0
    assert events(pg_conn)[0]['outcome'] == 'rejected'


def test_equivalent_uuid_spellings_are_the_same_retry(pg_conn, org_id, member_id, make_server):
    key = uuid.uuid4()
    server = make_server(org_id, member_id)
    assert call(server, 'add_signal', {'text': SECRET, 'request_id': str(key).upper()})['added']
    assert call(server, 'add_signal', {'text': SECRET, 'request_id': key.hex})['duplicate']


def test_explicit_request_ids_are_scoped_to_the_actual_person_and_organization(pg_conn, org_id, member_id, make_server):
    other_org = str(pg_conn.execute("INSERT INTO orgs(name,is_pilot) VALUES ('Another',true) RETURNING id").fetchone()['id'])
    other_user = str(pg_conn.execute("INSERT INTO users(email,password_hash) VALUES ('retry-other@example.test','x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(org_id,user_id) VALUES (%s,%s),(%s,%s)', (other_org,member_id,org_id,other_user))
    key = str(uuid.uuid4())
    for org, member in ((org_id,member_id), (other_org,member_id), (org_id,other_user)):
        result = call(make_server(org,member), 'add_signal', {'text':SECRET,'request_id':key})
        assert result.get('added'), result
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id IN (%s,%s)', (org_id,other_org)).fetchone()['n'] == 3


@pytest.mark.parametrize('explicit_empty', [False, True])
def test_legacy_retries_match_successes_written_before_optional_ids_existed(pg_conn, org_id, member_id, make_server, explicit_empty):
    legacy_args = {'text': SECRET, 'source': 'other', 'author': ''}
    legacy_hash = mcp_audit.args_hash('add_signal', legacy_args)
    mcp_audit.record(pg_conn, request_id=str(uuid.uuid4()), transport='stdio', tool='add_signal',
                     outcome='success', latency_ms=0, org_id=org_id, user_id=member_id,
                     arguments_hash=legacy_hash)
    args = {'text': SECRET, **({'request_id': ''} if explicit_empty else {})}
    assert call(make_server(org_id, member_id), 'add_signal', args)['duplicate']
    assert events(pg_conn)[1]['args_hash'] == legacy_hash
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id=%s', (org_id,)).fetchone()['n'] == 0


@pytest.mark.parametrize('reuse_id', [False, True])
def test_explicit_retry_ids_cannot_reset_or_avoid_shared_write_quotas(pg_conn, org_id, member_id, make_server, monkeypatch, reuse_id):
    monkeypatch.setattr(mcp_server, 'WRITES_PER_HOUR', 2)
    key = str(uuid.uuid4())
    first = {'text': SECRET, 'request_id': key}
    assert call(make_server(org_id, member_id), 'add_signal', first)['added']
    second = {**first, 'request_id': key if reuse_id else str(uuid.uuid4())}
    assert call(make_server(org_id, member_id), 'add_signal', second).get('duplicate' if reuse_id else 'added')
    third = {**first, 'request_id': str(uuid.uuid4())}
    result = call(make_server(org_id, member_id), 'add_signal', third)
    assert '2 changes per hour' in result['error'] and result['retry_after_seconds'] > 0
    assert events(pg_conn)[-1]['outcome'] == 'rate_limited'


def test_lite_mcp_must_not_use_shared_writes_even_with_suggest_grant(
    pg_conn, org_id, member_id, grant_id, make_server, monkeypatch,
):
    """A broad host grant never upgrades a free account's server-side plan."""
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    assert create_lite_plan(pg_conn, org_id)
    monkeypatch.setattr(settings, "app_base_url", "https://staging.ondatrace.example/")
    server = make_server(org_id, member_id, grant=grant_id)
    result = call(server, "add_signal", {"text": "This must never become shared."})
    assert result["upgrade_required"] is True
    assert result["upgrade_url"] == f"https://staging.ondatrace.example/orgs/{org_id}/billing/start"
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id=%s "
        "AND body='This must never become shared.'", (org_id,)
    ).fetchone()["n"] == 0
    readable = call(server, "list_projects")
    assert "projects" in readable


def test_verified_lite_owner_can_connect_when_mcp_pilot_paused(
    pg_conn, org_id, member_id, paused, monkeypatch,
):
    from pmo_agents.billing.lite_store import create_lite_plan
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", True)
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    assert create_lite_plan(pg_conn, org_id)
    owner = member_id
    pg_conn.execute("UPDATE user_orgs SET is_owner=true WHERE org_id=%s AND user_id=%s", (org_id, owner))
    # Email verification is mandatory; anonymous or unverified sessions fail.
    assert not mcp_rollout.org_allowed(pg_conn, org_id, owner)
    assert not mcp_rollout.org_allowed(pg_conn, org_id, None)
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (owner,))
    assert mcp_rollout.org_allowed(pg_conn, org_id, owner)
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read", "suggest", "decide"], owner) == ["read", "suggest"]
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", False)
    assert not mcp_rollout.org_allowed(pg_conn, org_id, owner)


def test_explicit_mcp_rollout_shutdown_overrides_lite_access(
    pg_conn, org_id, member_id, paused, monkeypatch,
):
    from pmo_agents.billing.lite_store import create_lite_plan
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", True)
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    assert create_lite_plan(pg_conn, org_id)
    owner = member_id
    pg_conn.execute("UPDATE user_orgs SET is_owner=true WHERE org_id=%s AND user_id=%s", (org_id, owner))
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (owner,))
    assert mcp_rollout.org_allowed(pg_conn, org_id, owner)
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    mcp_rollout.disable_org(pg_conn, org_id, "ops", reason="security hold")
    assert not mcp_rollout.org_allowed(pg_conn, org_id, owner)
    assert mcp_rollout.permitted_scopes(pg_conn, org_id, ["read", "suggest"], owner) == []
