import pytest

from pmo_agents.entitlements import EntitlementError, grant_entitlement
from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals
from pmo_agents.workspace_discovery import fetch_candidate_evidence, fetch_discovery_review
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result


def test_budget_pause_does_not_consume_message_retry_attempts(pg_conn, project_signals_entitled_org_id):
    from pmo_agents.llm_usage import AIBudgetReachedError
    org_id = project_signals_entitled_org_id
    first = _seed_inbox_message(pg_conn, org_id, "First signal")
    second = _seed_inbox_message(pg_conn, org_id, "Second signal")
    class Paused:
        calls = 0
        def send(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return text_result("No work signal")
            raise AIBudgetReachedError()
    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=Paused())
    assert result["messages_scanned"] == 1 and "spending limit" in result["ai_pause"]
    paused_id = next(iter(result["errors"]))
    remaining = pg_conn.execute("SELECT status, scan_attempts FROM inbox_messages WHERE id = %s", (paused_id,)).fetchone()
    assert remaining["status"] == "new" and remaining["scan_attempts"] == 0


@pytest.fixture()
def project_signals_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    return org_id


def _seed_inbox_message(conn, org_id, body, source="email", author=None):
    row = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, %s, %s, %s) RETURNING id",
        (org_id, source, author, body),
    ).fetchone()
    return str(row["id"])


def test_flagged_message_creates_suggestion_and_marks_reviewed(pg_conn, project_signals_entitled_org_id):
    org_id = project_signals_entitled_org_id
    message_id = _seed_inbox_message(pg_conn, org_id, "We really need to redesign onboarding, it's costing us customers.")

    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "flag_project_signal", {
                "suggested_name": "Onboarding Redesign",
                "rationale": "The message explicitly says onboarding needs a redesign and is costing customers.",
            }),
        ]),
    ])

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert result["messages_scanned"] == 1
    assert result["suggestions_created"] == 1

    inbox_row = pg_conn.execute("SELECT status FROM inbox_messages WHERE id = %s", (message_id,)).fetchone()
    assert inbox_row["status"] == "reviewed"

    suggestion = pg_conn.execute(
        "SELECT suggested_name, rationale, status, inbox_message_id FROM project_suggestions WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    assert suggestion["suggested_name"] == "Onboarding Redesign"
    assert suggestion["status"] == "open"
    assert str(suggestion["inbox_message_id"]) == message_id


def test_unflagged_message_marks_reviewed_with_no_suggestion(pg_conn, project_signals_entitled_org_id):
    org_id = project_signals_entitled_org_id
    message_id = _seed_inbox_message(pg_conn, org_id, "Reminder: standup moved to 10am tomorrow.")

    llm = FakeLLMClient([text_result("This is just a scheduling note, not a new project request.")])

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert result["messages_scanned"] == 1
    assert result["suggestions_created"] == 0

    inbox_row = pg_conn.execute("SELECT status FROM inbox_messages WHERE id = %s", (message_id,)).fetchone()
    assert inbox_row["status"] == "reviewed"

    count = pg_conn.execute("SELECT count(*) AS n FROM project_suggestions WHERE org_id = %s", (org_id,)).fetchone()["n"]
    assert count == 0


def test_max_messages_bounds_scan(pg_conn, project_signals_entitled_org_id):
    org_id = project_signals_entitled_org_id
    _seed_inbox_message(pg_conn, org_id, "First message.")
    _seed_inbox_message(pg_conn, org_id, "Second message.")

    llm = FakeLLMClient([text_result("no signal")])
    result = scan_inbox_for_project_signals(pg_conn, org_id, max_messages=1, llm_client=llm)

    assert result["messages_scanned"] == 1
    remaining_new = pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s AND status = 'new'", (org_id,)
    ).fetchone()["n"]
    assert remaining_new == 1


def test_scan_without_entitlement_raises(pg_conn, org_id):
    _seed_inbox_message(pg_conn, org_id, "Some message.")
    with pytest.raises(EntitlementError):
        scan_inbox_for_project_signals(pg_conn, org_id, llm_client=FakeLLMClient([]))


class _FailsOn:
    """Classifies every message as not-a-project except those whose body contains `marker`."""

    def __init__(self, marker):
        self.marker = marker

    def send(self, system, messages, tools):
        if self.marker in messages[0]["content"]:
            raise RuntimeError("cannot classify this")
        return text_result("not a project")


def _scan_attempts(conn, message_id):
    return conn.execute("SELECT scan_attempts FROM inbox_messages WHERE id = %s", (message_id,)).fetchone()["scan_attempts"]


def test_a_message_that_fails_while_others_succeed_is_counted_against(pg_conn, project_signals_entitled_org_id):
    org_id = project_signals_entitled_org_id
    good = _seed_inbox_message(pg_conn, org_id, "fine")
    bad = _seed_inbox_message(pg_conn, org_id, "poison")

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=_FailsOn("poison"))

    assert list(result["errors"]) == [bad]
    assert (_scan_attempts(pg_conn, good), _scan_attempts(pg_conn, bad)) == (0, 1)


def test_a_scan_where_every_message_fails_counts_against_none(pg_conn, project_signals_entitled_org_id):
    """Every call failing looks like an outage, not a run of bad messages. Counting it would write
    off a whole backlog after a few minutes of downtime."""
    org_id = project_signals_entitled_org_id
    ids = [_seed_inbox_message(pg_conn, org_id, "poison one"), _seed_inbox_message(pg_conn, org_id, "poison two")]

    scan_inbox_for_project_signals(pg_conn, org_id, llm_client=_FailsOn("poison"))

    assert [_scan_attempts(pg_conn, i) for i in ids] == [0, 0]


def test_a_message_that_used_up_its_attempts_is_no_longer_scanned(pg_conn, project_signals_entitled_org_id):
    org_id = project_signals_entitled_org_id
    bad = _seed_inbox_message(pg_conn, org_id, "poison")
    llm = _FailsOn("poison")

    # MAX_SCAN_ATTEMPTS; a fresh good message each time keeps the scan from looking like an outage.
    # Each is different text: an exact repeat would reuse an earlier classification without a model
    # call, which proves nothing about the model being up.
    for i in range(3):
        _seed_inbox_message(pg_conn, org_id, f"fine {i}")
        scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)
    _seed_inbox_message(pg_conn, org_id, "fine 3")
    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert bad not in result["errors"]
    assert _scan_attempts(pg_conn, bad) == 3


def test_messages_are_classified_concurrently_and_written_in_order(pg_conn, project_signals_entitled_org_id, monkeypatch):
    """With concurrency on, every message still gets its own decision and every write lands. The fake
    answers by message content, so the order the threads call it in doesn't matter."""
    import threading
    import time

    from pmo_agents.llm_client import CountingLLMClient

    monkeypatch.setattr("pmo_agents.project_signal_agent.agent.CLASSIFY_CONCURRENCY", 4)
    org_id = project_signals_entitled_org_id
    bodies = [f"Project Falcon {i}: the launch date is at risk" for i in range(6)] + ["lunch anyone?"] * 3
    for body in bodies:
        _seed_inbox_message(pg_conn, org_id, body)

    threads_seen = set()

    class ByContentFake:
        def send(self, system, messages, tools):
            threads_seen.add(threading.get_ident())
            # A real model call takes time. Without a pause, one pool thread can finish every message
            # before the pool starts a second, and the concurrency check below fails at random.
            time.sleep(0.02)
            body = messages[0]["content"].split("Message:\n", 1)[1]
            if body.startswith("Project Falcon"):
                return tool_call_result([("c", "flag_project_signal", {"suggested_name": body.split(":")[0], "rationale": "r"})])
            return text_result("chatter")

    meter = CountingLLMClient(ByContentFake())
    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=meter)

    assert result["messages_scanned"] == 9 and result["suggestions_created"] == 6
    assert meter.calls == 7          # the three identical "lunch anyone?" messages are classified once
    names = {r["suggested_name"] for r in pg_conn.execute(
        "SELECT suggested_name FROM project_suggestions WHERE org_id = %s", (org_id,)
    ).fetchall()}
    assert names == {f"Project Falcon {i}" for i in range(6)}
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s AND status = 'new'", (org_id,)
    ).fetchone()["n"] == 0
    assert len(threads_seen) > 1



def test_smartsheet_signal_flows_into_private_discovered_work_with_native_link(
    pg_conn, project_signals_entitled_org_id, member_id,
):
    org_id = project_signals_entitled_org_id
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (member_id, org_id),
    )
    source_url = "https://app.smartsheet.com/sheets/abc?rowId=9001"
    message_id = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, author, body, source_url, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'laura@example.com',
                   'Smartsheet: Customer Launch Plan\nTask: SSO cutover\nStatus: At Risk',
                   %s, true, %s)
           RETURNING id""",
        (org_id, source_url, member_id),
    ).fetchone()["id"])

    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "flag_project_signal", {
                "suggested_name": "Customer Launch",
                "rationale": "The row describes coordinated launch work with an at-risk SSO cutover.",
            }),
        ]),
    ])
    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert result["messages_scanned"] == 1
    assert result["suggestions_created"] == 1
    assert result["discovery_candidates"] == 1
    assert pg_conn.execute(
        "SELECT status FROM inbox_messages WHERE id = %s", (message_id,)
    ).fetchone()["status"] == "reviewed"

    review = fetch_discovery_review(pg_conn, org_id, member_id)
    assert len(review["candidates"]) == 1
    candidate = review["candidates"][0]
    assert candidate["working_name"] == "Customer Launch"
    evidence = fetch_candidate_evidence(
        pg_conn, org_id, str(candidate["id"]), member_id
    )
    assert len(evidence) == 1
    assert evidence[0]["source"] == "smartsheet_signal"
    assert evidence[0]["source_url"] == source_url

    outsider = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('smartsheet-outsider@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (outsider, org_id),
    )
    assert fetch_discovery_review(pg_conn, org_id, outsider)["candidates"] == []


def test_a_flag_without_the_works_name_is_retried_then_fails_only_that_message(pg_conn, project_signals_entitled_org_id, monkeypatch):
    from pmo_agents.project_signal_agent import agent
    monkeypatch.setattr(agent, "CLASSIFY_CONCURRENCY", 1)
    org_id = project_signals_entitled_org_id
    fixed = _seed_inbox_message(pg_conn, org_id, "Ledger Move cutover planning starts Monday.")
    broken = _seed_inbox_message(pg_conn, org_id, "Beacon redesign kickoff.")
    # PostgreSQL now() is transaction-stable, so make the scripted inbox replay order explicit.
    pg_conn.execute("UPDATE inbox_messages SET created_at=now()-interval '1 minute' WHERE id=%s", (fixed,))
    nameless = tool_call_result([("c1", "flag_project_signal", {"rationale": "Work exists."})])
    llm = FakeLLMClient([
        nameless,                                                      # first message: retried...
        tool_call_result([("c2", "flag_project_signal", {"suggested_name": "Ledger Move", "rationale": "Cutover."})]),
        nameless, nameless,                                            # second: still nameless after a retry
    ])

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert result["suggestions_created"] == 1 and list(result["errors"]) == [broken]
    statuses = {str(r["id"]): r["status"] for r in pg_conn.execute(
        "SELECT id, status FROM inbox_messages WHERE id = ANY(%s::uuid[])", ([fixed, broken],)).fetchall()}
    assert statuses[broken] == "new" and statuses[fixed] != "new"



class _NoClassifierCalls:
    def send(self, *args, **kwargs):
        raise AssertionError("exact repeated classification should not call the model")


def test_exact_repeated_negative_signal_reuses_prior_classification(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Reminder: recurring portfolio sync is at 10am."
    _seed_inbox_message(pg_conn, org_id, body, source="email", author="ops@example.com")
    first = scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("routine scheduling")]),
    )
    assert first["ai_classifications"] == 1 and first["classifications_reused"] == 0

    repeated = _seed_inbox_message(pg_conn, org_id, body, source="email", author="ops@example.com")
    second = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=_NoClassifierCalls())

    assert second["messages_scanned"] == 1
    assert second["suggestions_created"] == 0
    assert second["classifications_reused"] == 1 and second["ai_classifications"] == 0
    assert pg_conn.execute(
        "SELECT status FROM inbox_messages WHERE id=%s", (repeated,)
    ).fetchone()["status"] == "reviewed"


def test_exact_repeated_positive_signal_reuses_name_and_rationale(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Beacon launch cutover planning begins Monday."
    answer = {
        "suggested_name": "Beacon",
        "rationale": "The message describes coordinated Beacon launch cutover work.",
    }
    _seed_inbox_message(pg_conn, org_id, body, source="slack", author="pm@example.com")
    scan_inbox_for_project_signals(
        pg_conn, org_id,
        llm_client=FakeLLMClient([tool_call_result([("c1", "flag_project_signal", answer)])]),
    )

    repeated = _seed_inbox_message(pg_conn, org_id, body, source="slack", author="pm@example.com")
    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=_NoClassifierCalls())

    assert result["classifications_reused"] == 1 and result["ai_classifications"] == 0
    copied = pg_conn.execute(
        """SELECT suggested_name,rationale FROM project_suggestions
           WHERE inbox_message_id=%s""",
        (repeated,),
    ).fetchone()
    assert copied["suggested_name"] == answer["suggested_name"]
    assert copied["rationale"] == answer["rationale"]


@pytest.mark.parametrize("changed", ["source", "author", "body"])
def test_nonidentical_signal_never_reuses_prior_classification(
    pg_conn, project_signals_entitled_org_id, changed,
):
    org_id = project_signals_entitled_org_id
    original = {"body": "Beacon launch cutover planning begins Monday.", "source": "email", "author": "pm@example.com"}
    _seed_inbox_message(pg_conn, org_id, **original)
    scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("classified once")]),
    )

    new = dict(original)
    if changed == "source":
        new["source"] = "slack"
    elif changed == "author":
        new["author"] = "other@example.com"
    else:
        new["body"] += " Vendor rehearsal added."
    _seed_inbox_message(pg_conn, org_id, **new)
    result = scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("fresh classification")]),
    )

    assert result["classifications_reused"] == 0 and result["ai_classifications"] == 1


def test_revoked_prior_signal_cannot_seed_classification_reuse(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Beacon launch cutover planning begins Monday."
    first = _seed_inbox_message(pg_conn, org_id, body, source="email", author="pm@example.com")
    scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("classified once")]),
    )
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (first,))

    _seed_inbox_message(pg_conn, org_id, body, source="email", author="pm@example.com")
    result = scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("fresh classification")]),
    )
    assert result["classifications_reused"] == 0 and result["ai_classifications"] == 1



def test_ai_classification_cap_defers_only_fresh_messages_not_exact_reuse(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    repeated_body = "Routine portfolio sync is at 10am."
    _seed_inbox_message(pg_conn, org_id, repeated_body, source="email", author="ops@example.com")
    scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("routine")]),
    )

    repeated = _seed_inbox_message(
        pg_conn, org_id, repeated_body, source="email", author="ops@example.com",
    )
    fresh = _seed_inbox_message(
        pg_conn, org_id, "Brand new Beacon cutover update.", source="email", author="pm@example.com",
    )
    result = scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=_NoClassifierCalls(), max_ai_classifications=0,
    )

    assert result["messages_scanned"] == 1
    assert result["classifications_reused"] == 1
    assert result["ai_classifications"] == 0
    assert result["messages_deferred_for_ai_limit"] == 1
    statuses = {
        str(r["id"]): r["status"] for r in pg_conn.execute(
            "SELECT id,status FROM inbox_messages WHERE id=ANY(%s::uuid[])",
            ([repeated, fresh],),
        ).fetchall()
    }
    assert statuses[repeated] == "reviewed"
    assert statuses[fresh] == "new"



def test_exact_signal_reuse_lookup_has_hash_index(pg_conn):
    row = pg_conn.execute(
        """SELECT indexdef FROM pg_indexes
           WHERE schemaname=current_schema()
             AND indexname='inbox_signal_reuse_lookup_idx'"""
    ).fetchone()
    assert row is not None
    assert 'signal_classification_version' in row['indexdef']
    assert 'md5(body)' in row['indexdef']
    assert "status = 'reviewed'" in row['indexdef']



def test_old_classifier_version_cannot_seed_exact_reuse(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Beacon launch cutover planning begins Monday."
    first = _seed_inbox_message(
        pg_conn, org_id, body, source="email", author="pm@example.com",
    )
    scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("classified once")]),
    )
    stored = pg_conn.execute(
        "SELECT signal_classification_version FROM inbox_messages WHERE id=%s", (first,)
    ).fetchone()["signal_classification_version"]
    assert stored and len(stored) == 64

    pg_conn.execute(
        "UPDATE inbox_messages SET signal_classification_version='old-contract' WHERE id=%s",
        (first,),
    )
    _seed_inbox_message(
        pg_conn, org_id, body, source="email", author="pm@example.com",
    )
    result = scan_inbox_for_project_signals(
        pg_conn, org_id, llm_client=FakeLLMClient([text_result("fresh contract judgment")]),
    )

    assert result["classifications_reused"] == 0
    assert result["ai_classifications"] == 1



def test_exact_duplicates_in_same_scan_share_one_classifier_call(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Beacon launch cutover planning begins Monday."
    first = _seed_inbox_message(pg_conn, org_id, body, source="slack", author="pm@example.com")
    second = _seed_inbox_message(pg_conn, org_id, body, source="slack", author="pm@example.com")
    answer = {
        "suggested_name": "Beacon",
        "rationale": "The message describes coordinated Beacon launch cutover work.",
    }
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_project_signal", answer)]),
    ])

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=llm)

    assert result["messages_scanned"] == 2
    assert result["ai_classifications"] == 1
    assert result["classifications_reused"] == 1
    assert result["same_scan_classifications_reused"] == 1
    rows = pg_conn.execute(
        """SELECT inbox_message_id,suggested_name,rationale
           FROM project_suggestions
           WHERE inbox_message_id=ANY(%s::uuid[])
           ORDER BY inbox_message_id""",
        ([first, second],),
    ).fetchall()
    assert len(rows) == 2
    assert {r["suggested_name"] for r in rows} == {"Beacon"}
    assert {r["rationale"] for r in rows} == {answer["rationale"]}


def test_same_scan_personal_messages_from_different_owners_do_not_share_classification(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    owners = []
    for n in range(2):
        uid = str(pg_conn.execute(
            "INSERT INTO users(email,password_hash) VALUES(%s,'x') RETURNING id",
            (f"signal-owner-{n}@example.com",),
        ).fetchone()["id"])
        pg_conn.execute("INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)", (uid, org_id))
        owners.append(uid)

    body = "Private note: Beacon cutover planning begins Monday."
    for owner in owners:
        pg_conn.execute(
            """INSERT INTO inbox_messages
               (org_id,source,author,body,is_personal,owner_user_id)
               VALUES(%s,'email','pm@example.com',%s,true,%s)""",
            (org_id, body, owner),
        )

    result = scan_inbox_for_project_signals(
        pg_conn, org_id,
        llm_client=FakeLLMClient([text_result("routine"), text_result("routine")]),
    )

    assert result["ai_classifications"] == 2
    assert result["same_scan_classifications_reused"] == 0
    assert result["classifications_reused"] == 0


def test_failed_same_scan_representative_does_not_mark_duplicate_reviewed(
    pg_conn, project_signals_entitled_org_id,
):
    org_id = project_signals_entitled_org_id
    body = "Beacon launch cutover planning begins Monday."
    first = _seed_inbox_message(pg_conn, org_id, body, source="email", author="pm@example.com")
    second = _seed_inbox_message(pg_conn, org_id, body, source="email", author="pm@example.com")

    class Failing:
        def send(self, **kwargs):
            raise RuntimeError("provider unavailable")

    result = scan_inbox_for_project_signals(pg_conn, org_id, llm_client=Failing())

    assert result["messages_scanned"] == 0
    assert result["ai_classifications"] == 1
    assert result["same_scan_classifications_reused"] == 0
    assert result["messages_deferred_for_ai_limit"] == 1
    statuses = {
        str(r["id"]): (r["status"], r["scan_attempts"])
        for r in pg_conn.execute(
            "SELECT id,status,scan_attempts FROM inbox_messages WHERE id=ANY(%s::uuid[])",
            ([first, second],),
        ).fetchall()
    }
    assert statuses[first] == ("new", 0)
    assert statuses[second] == ("new", 0)
