"""Approved changes to Jira issues: JiraWriteTarget, tool_updates' offer / connect / view-only, and the
Today approval that sends a change to Jira with Undo."""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from pmo_agents import jira_import, tool_updates, write_back
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.jira_write import JiraWriteTarget
from pmo_agents.connectors.tools import create_org_connector
from tests.fixtures.jira_fixtures import use_fake_jira

SITE = "https://acme.atlassian.net"
CLOUD = "1324a887-45db-1bf4-1e99-ef0ff456d421"
TOKENS = {"access_token": "a1", "refresh_token": "r1",
          "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}


class FakeJiraIssues:
    """One issue, PLAT-12, with a small workflow, an assignable user, and the caller's permissions."""

    def __init__(self, permissions=("EDIT_ISSUES", "TRANSITION_ISSUES", "ASSIGN_ISSUES", "ADD_COMMENTS")):
        self.fields = {"summary": "SSO login", "duedate": "2026-10-20",
                       "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                       "assignee": {"displayName": "Ana", "accountId": "acc-ana"}}
        self.permissions = set(permissions)
        self.comments = []
        self.writes = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path.endswith("/mypermissions"):
            wanted = request.url.params["permissions"].split(",")
            return httpx.Response(200, json={"permissions": {p: {"havePermission": p in self.permissions} for p in wanted}})
        if path.endswith("/issue/PLAT-12") and method == "GET":
            return httpx.Response(200, json={"key": "PLAT-12", "fields": self.fields})
        if path.endswith("/issue/PLAT-12") and method == "PUT":
            if "EDIT_ISSUES" not in self.permissions:
                return httpx.Response(400, json={"errorMessages": ["You do not have permission to edit issues."]})
            self.fields.update(body["fields"]); self.writes.append(("edit", body["fields"]))
            return httpx.Response(204)
        if path.endswith("/issue/PLAT-12/transitions") and method == "GET":
            return httpx.Response(200, json={"transitions": [
                {"id": "11", "to": {"name": "To Do", "statusCategory": {"key": "new"}}},
                {"id": "31", "to": {"name": "Done", "statusCategory": {"key": "done"}}},
                {"id": "41", "to": {"name": "Blocked", "statusCategory": {"key": "indeterminate"}}},
            ]})
        if path.endswith("/issue/PLAT-12/transitions") and method == "POST":
            to = {"11": ("To Do", "new"), "31": ("Done", "done"), "41": ("Blocked", "indeterminate")}[body["transition"]["id"]]
            self.fields["status"] = {"name": to[0], "statusCategory": {"key": to[1]}}
            self.writes.append(("transition", body["transition"]["id"]))
            return httpx.Response(204)
        if path.endswith("/user/assignable/search"):
            q = request.url.params["query"].lower()
            people = [{"displayName": "Ana", "accountId": "acc-ana"}, {"displayName": "Leo Park", "accountId": "acc-leo"}]
            return httpx.Response(200, json=[p for p in people if q in p["displayName"].lower()])
        if path.endswith("/issue/PLAT-12/assignee"):
            name = {"acc-ana": "Ana", "acc-leo": "Leo Park"}.get(body["accountId"])
            self.fields["assignee"] = {"displayName": name, "accountId": body["accountId"]}
            self.writes.append(("assign", body["accountId"]))
            return httpx.Response(204)
        if path.endswith("/issue/PLAT-12/comment"):
            self.comments.append(" ".join(par["content"][0]["text"] for par in body["body"]["content"]))
            return httpx.Response(201, json={"id": "c1"})
        return httpx.Response(404)


@pytest.fixture()
def jira(monkeypatch):
    fake = FakeJiraIssues()

    class _Site:  # every JiraSite in this test talks to the fake
        transport = httpx.MockTransport(fake.handler)

    use_fake_jira(monkeypatch, _Site)
    return fake


def _target():
    return JiraWriteTarget({"site_url": SITE}, {**TOKENS, "cloud_id": CLOUD})


def test_reads_and_writes_each_field_in_ondatrace_terms(jira):
    t = _target()
    assert (t.read_field("issue", "PLAT-12", "due_date"), t.read_field("issue", "PLAT-12", "status"),
            t.read_field("issue", "PLAT-12", "owner")) == ("2026-10-20", "in_progress", "Ana")

    t.write_field("issue", "PLAT-12", "due_date", "2026-11-03")
    t.write_field("issue", "PLAT-12", "status", "blocked")       # a status named Blocked wins
    t.write_field("issue", "PLAT-12", "owner", "Leo Park")
    t.add_note("issue", "PLAT-12", "Ondatrace moved the due date.")

    assert jira.writes == [("edit", {"duedate": "2026-11-03"}), ("transition", "41"), ("assign", "acc-leo")]
    assert t.read_field("issue", "PLAT-12", "status") == "blocked" and jira.comments == ["Ondatrace moved the due date."]


def test_a_move_the_workflow_doesnt_allow_and_an_unknown_person_are_refused(jira):
    with pytest.raises(ConnectorError, match="no step to cancelled"):
        _target().write_field("issue", "PLAT-12", "status", "cancelled")
    with pytest.raises(ConnectorError, match="exactly one person called Zed"):
        _target().write_field("issue", "PLAT-12", "owner", "Zed")


def test_allowed_fields_follow_the_persons_jira_permissions(jira):
    assert _target().allowed_fields("issue", "PLAT-12") == {"due_date", "title", "status", "owner"}
    jira.permissions = set()
    assert _target().allowed_fields("issue", "PLAT-12") == frozenset()


# --- tool_updates: what the approval card offers ---------------------------------------------------

@pytest.fixture()
def setup(pg_conn, org_id):
    user = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('ana@acme.example', 'x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org_id))
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    connector = create_org_connector(pg_conn, org_id, project, jira_import.PROJECT_TYPE, "ppm",
                                     config={"site_url": SITE, "project_key": "PLAT"}, credentials={"email": "x@y.z", "api_token": "t"})
    task = str(pg_conn.execute(
        "INSERT INTO tasks (project_id, title, owner, status, due_date, external_id, external_source) "
        "VALUES (%s, 'SSO login', 'Ana', 'in_progress', '2026-10-20', 'PLAT-12', %s) RETURNING id",
        (project, connector),
    ).fetchone()["id"])
    proposal = dict(pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, project_id, target_type, target_id, field_name, proposed_value, "
        "current_value, rationale, status, proposed_by) VALUES (%s, %s, 'task', %s, 'due_date', %s::jsonb, "
        "%s::jsonb, 'PLAT-412 slipped two sprints.', 'open', 'test') RETURNING *",
        (org_id, project, task, json.dumps("2026-11-03"), json.dumps("2026-10-20")),
    ).fetchone())
    return {"user": user, "proposal": proposal, "task": task}


def _personal(pg_conn, org_id, user):
    return jira_import.connect_personal(pg_conn, org_id, user, [{"cloud_id": CLOUD, "url": SITE, "name": "Acme"}], TOKENS)[0]


def test_nothing_is_offered_until_the_owner_turns_jira_updates_on(pg_conn, org_id, setup, jira):
    assert tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"]) is None


def test_the_offer_depends_on_the_persons_own_jira_account(pg_conn, org_id, setup, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)

    first = tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"])
    assert first.state == "connect" and first.connect_url.endswith("/sources/jira/connect-mine")

    _personal(pg_conn, org_id, setup["user"])
    offer = tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"])
    assert (offer.state, offer.message) == ("offer", "Also update PLAT-12 in Jira")


def test_a_view_only_jira_account_gets_a_note_not_an_offer(pg_conn, org_id, setup, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _personal(pg_conn, org_id, setup["user"])
    jira.permissions = set()

    note = tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"])

    assert note.state == "view_only"
    assert note.message.startswith("Your Jira account can view PLAT-12 but can't change it")


def test_start_dates_stay_in_ondatrace(pg_conn, org_id, setup, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    option = tool_updates.option_for(pg_conn, org_id, setup["user"], {**setup["proposal"], "field_name": "planned_start_date"})
    assert option.state == "unsupported" and "no standard start-date field" in option.message


def test_sending_writes_as_the_approver_comments_and_can_be_undone(pg_conn, org_id, setup, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _personal(pg_conn, org_id, setup["user"])
    user = {"id": setup["user"], "email": "ana@acme.example"}
    option = tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"])

    change = tool_updates.send(pg_conn, org_id, user, setup["proposal"], option)

    assert change["status"] == "applied" and jira.fields["duedate"] == "2026-11-03"
    assert "approved by ana@acme.example" in jira.comments[0] and "PLAT-412 slipped" in jira.comments[0]
    write_back.revert_change(pg_conn, org_id, str(change["id"]), setup["user"])
    assert jira.fields["duedate"] == "2026-10-20"


def test_a_jira_edit_since_approval_is_not_overwritten(pg_conn, org_id, setup, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _personal(pg_conn, org_id, setup["user"])
    option = tool_updates.option_for(pg_conn, org_id, setup["user"], setup["proposal"])
    jira.fields["duedate"] = "2026-10-25"               # someone changed it in Jira meanwhile

    change = tool_updates.send(pg_conn, org_id, {"id": setup["user"], "email": "a"}, setup["proposal"], option)

    assert change["status"] == "stale" and jira.fields["duedate"] == "2026-10-25"
