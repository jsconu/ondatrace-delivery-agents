""""Check now" on the Industry watch page queues a check for the background worker (migration 102)
instead of running a one-to-two-minute web search inside the request."""

import dataclasses

from pmo_agents.industry_watch import tools
from pmo_agents.llm_client import LLMTurnResult, ToolCall
from pmo_agents.worker.jobs import JobContext, build_catalog
from pmo_agents.worker.runner import tick
from tests.fixtures.personas import FakeLLMClient
from tests.fixtures.worker_fixtures import Clock, factory, open_test_transaction  # noqa: F401

JOB = tools.REQUESTED_CHECK_JOB


def _project(conn, org_id):
    conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal 2.0', 'finalized')", (org_id,))


def _enable(conn, org_id, enabled=True):
    tools.save_profile(conn, org_id, enabled, {"industry": "Healthcare software"})


def _finish_only():
    call = ToolCall(id="1", name="finish", input={})
    return FakeLLMClient([LLMTurnResult(
        text="", tool_calls=[call], stop_reason="tool_use",
        raw_content=[{"type": "tool_use", "id": "1", "name": "finish", "input": {}}],
    )])


def _run(pg_conn, llm, clock=None):
    clock = clock or Clock()
    spec = next(s for s in build_catalog() if s.name == JOB)
    return tick([spec], dataclasses.replace(JobContext(llm_client=llm), clock=clock), factory(pg_conn), clock)


def _requested(pg_conn, org_id):
    return tools.check_state(pg_conn, org_id)["requested_at"]


def test_a_check_can_only_be_requested_while_the_watch_is_on_and_only_once(pg_conn, org_id):
    assert not tools.request_check(pg_conn, org_id)          # no profile yet
    _enable(pg_conn, org_id)
    assert tools.request_check(pg_conn, org_id)
    assert not tools.request_check(pg_conn, org_id)          # already waiting

    _enable(pg_conn, org_id, enabled=False)                  # turning the watch off drops it
    assert _requested(pg_conn, org_id) is None


def test_the_worker_runs_a_requested_check_and_clears_the_request(pg_conn, org_id):
    _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    tools.request_check(pg_conn, org_id)

    [outcome] = _run(pg_conn, _finish_only())

    assert outcome.status == "succeeded" and outcome.scope_key == org_id
    state = tools.check_state(pg_conn, org_id)
    assert state["requested_at"] is None
    assert state["last"]["status"] == "succeeded" and state["last"]["result"]["items"] == 0
    assert tools.fetch_profile(pg_conn, org_id)["last_run_at"] is not None


def test_a_failed_check_is_reported_once_rather_than_retried(pg_conn, org_id):
    _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    tools.request_check(pg_conn, org_id)
    clock = Clock()

    [outcome] = _run(pg_conn, FakeLLMClient([]), clock)      # the model call raises

    assert outcome.status == "failed"
    assert _requested(pg_conn, org_id) is None               # cleared even though the run rolled back
    clock.advance(minutes=5)
    assert _run(pg_conn, FakeLLMClient([]), clock) == []     # nothing left to run


import pytest


@pytest.fixture(autouse=True)
def _purchased_industry_insights(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
