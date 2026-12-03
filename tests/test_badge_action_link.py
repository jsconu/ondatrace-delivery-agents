from pmo_agents.budget.tools import set_budget_amount
from pmo_agents.risk_agent.tools import upsert_issue_from_candidate
from pmo_agents.task_update_agent.tools import fetch_native_tasks, suggest_task_update
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_task
from webapp.queries import badge_action_link


def test_first_contact_and_century_club_link_to_general_pages(pg_conn, org_id):
    assert badge_action_link(pg_conn, org_id, "first_contact")["url"] == f"/orgs/{org_id}/getting-started"
    assert badge_action_link(pg_conn, org_id, "century_club")["url"] == f"/orgs/{org_id}/today"


def test_suggestion_slayer_links_to_a_project_with_a_real_pending_suggestion(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Needs Review")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")

    class _Ctx:
        def __init__(self):
            self.project_id = project_id
            self.operating_mode = "coaching"
            self.native_tasks_by_id = {str(t["id"]): t for t in fetch_native_tasks(pg_conn, project_id)}
            self.applied_count = 0
            self.suggested_count = 0

    suggest_task_update(pg_conn, _Ctx(), task_id, "status", "done", "A rationale.")

    result = badge_action_link(pg_conn, org_id, "suggestion_slayer")
    assert result["url"] == f"/orgs/{org_id}/projects/{project_id}/task-updates"
    assert "Needs Review" in result["hint"]


def test_suggestion_slayer_falls_back_when_nothing_pending(pg_conn, org_id):
    result = badge_action_link(pg_conn, org_id, "suggestion_slayer")
    assert result["url"] == f"/orgs/{org_id}/projects"


def test_budget_boss_links_to_a_project_missing_a_budget(pg_conn, org_id):
    with_budget = seed_project(pg_conn, org_id, "Has Budget")
    set_budget_amount(pg_conn, with_budget, 5000.0)
    without_budget = seed_project(pg_conn, org_id, "No Budget Yet")

    result = badge_action_link(pg_conn, org_id, "budget_boss")
    assert result["url"] == f"/orgs/{org_id}/projects/{without_budget}/resources"
    assert "No Budget Yet" in result["hint"]


def test_budget_boss_falls_back_to_new_project_when_all_have_budgets(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Fully Funded")
    set_budget_amount(pg_conn, project_id, 1000.0)

    result = badge_action_link(pg_conn, org_id, "budget_boss")
    assert result["url"] == f"/orgs/{org_id}/intake/new"


def test_issue_terminator_links_to_a_project_with_an_open_issue(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Has An Issue")
    upsert_issue_from_candidate(
        pg_conn, project_id, "overdue_dep",
        {"risk_description": "A dependency is overdue.", "category": "dependency", "severity": "high", "evidence": []},
        "Escalate",
    )

    result = badge_action_link(pg_conn, org_id, "issue_terminator")
    assert result["url"] == f"/orgs/{org_id}/projects/{project_id}"
    assert "Has An Issue" in result["hint"]


def test_closer_links_to_a_finalized_not_yet_closed_project(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Ready To Close")
    pg_conn.execute("UPDATE projects SET status = 'finalized' WHERE id = %s", (project_id,))

    result = badge_action_link(pg_conn, org_id, "closer")
    assert result["url"] == f"/orgs/{org_id}/projects/{project_id}"


def test_town_crier_links_to_a_finalized_project(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Active Project")
    pg_conn.execute("UPDATE projects SET status = 'finalized' WHERE id = %s", (project_id,))

    result = badge_action_link(pg_conn, org_id, "town_crier")
    assert result["url"] == f"/orgs/{org_id}/projects/{project_id}"


def test_unknown_badge_key_falls_back_to_projects_list(pg_conn, org_id):
    result = badge_action_link(pg_conn, org_id, "not_a_real_badge")
    assert result["url"] == f"/orgs/{org_id}/projects"
