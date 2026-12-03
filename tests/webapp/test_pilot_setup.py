"""A pilot organization's first visit: each person's role, the Owner's choice of sources, Today
following the role, and connecting only the chosen sources."""

import pytest

from pmo_agents import pilot_setup
from pmo_agents.config import settings
from pmo_agents.project_members import resolve_today_scope, shows_per_source


@pytest.fixture()
def pilot(monkeypatch, pg_conn, org_id):
    monkeypatch.setattr(settings, "pilot_setup", True)
    pg_conn.execute("UPDATE orgs SET is_pilot = true, pilot_sources = NULL WHERE id = %s", (org_id,))


def _project(pg_conn, org_id, name="Portal 2.0"):
    return str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status, finalized_at) VALUES (%s, %s, 'finalized', now()) RETURNING id",
        (org_id, name)).fetchone()["id"])


def test_the_owner_answers_role_then_sources_then_carries_on(pilot, client, org_id, pg_conn, test_user):
    first = client.get(f"/orgs/{org_id}/today", follow_redirects=False)
    assert first.status_code == 303
    assert first.headers["location"] == f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today"
    page = client.get(f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today")
    assert "What do you do here?" in page.text

    after_role = client.post(f"/orgs/{org_id}/pilot-setup/role",
                             data={"work_role": "leader", "next": f"/orgs/{org_id}/today"}, follow_redirects=False)
    assert after_role.headers["location"].startswith(f"/orgs/{org_id}/pilot-setup")
    assert "Choose this pilot's sources" in client.get(after_role.headers["location"]).text

    invalid = client.post(f"/orgs/{org_id}/pilot-setup/sources",
                           data={"sources": ["slack", "unsupported"]}, follow_redirects=False)
    assert invalid.status_code == 400 and 'id="sources-error"' in invalid.text
    assert pilot_setup.chosen_sources(pg_conn, org_id) is None

    after_sources = client.post(f"/orgs/{org_id}/pilot-setup/sources",
                                data={"sources": ["slack", "jira", "microsoft_365"], "next": f"/orgs/{org_id}/today"},
                                follow_redirects=False)
    assert pilot_setup.chosen_sources(pg_conn, org_id) == ["slack", "jira", "microsoft_365"]
    assert "Where does your team meet?" in client.get(after_sources.headers["location"]).text

    untold = client.post(f"/orgs/{org_id}/pilot-setup/meetings", data={"tools": ["zoom"]}, follow_redirects=False)
    assert untold.status_code == 400 and 'id="meetings-error"' in untold.text
    after_meetings = client.post(f"/orgs/{org_id}/pilot-setup/meetings",
                                 data={"tools": ["zoom", "teams"], "participants_told": "yes",
                                       "next": f"/orgs/{org_id}/today"}, follow_redirects=False)
    assert pilot_setup.meeting_tools(pg_conn, org_id) == ["zoom", "teams"]
    assert pg_conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()[
        "meeting_analysis_enabled"]   # answering turns transcripts on
    assert "What is this pilot for?" in client.get(after_meetings.headers["location"]).text

    blank = client.post(f"/orgs/{org_id}/pilot-setup/outcome", data={"outcome": "  ", "commitments": "Keep me"},
                        follow_redirects=False)
    assert blank.status_code == 400 and pilot_setup.outcome(pg_conn, org_id) is None
    assert 'id="outcome-error"' in blank.text and "Keep me" in blank.text   # what was typed survives
    done = client.post(f"/orgs/{org_id}/pilot-setup/outcome", data={
        "outcome": "Launch Portal 2.0 by March", "leader_user_id": test_user["id"],
        "commitments": "Billing migration by Jan 15\n\nSecurity sign-off before launch", "next": f"/orgs/{org_id}/today",
    }, follow_redirects=False)
    assert done.headers["location"] == f"/orgs/{org_id}/today"
    goal = pilot_setup.outcome(pg_conn, org_id)
    assert goal["outcome"] == "Launch Portal 2.0 by March" and goal["leader_email"] == test_user["email"]
    assert goal["commitments"] == ["Billing migration by Jan 15", "Security sign-off before launch"]
    assert "Working toward: <b>Launch Portal 2.0 by March</b>" in client.get(f"/orgs/{org_id}/today").text
    assert client.get(f"/orgs/{org_id}/today", follow_redirects=False).status_code == 200
    sources = client.get(f"/orgs/{org_id}/sources").text
    assert "This pilot reads Slack, Jira, Microsoft 365, plus meeting transcripts." in sources


def test_setup_never_sends_people_off_site(pilot, client, org_id):
    response = client.post(f"/orgs/{org_id}/pilot-setup/role",
                           data={"work_role": "leader", "next": "https://evil.example/x"}, follow_redirects=False)
    assert "evil.example" not in response.headers["location"]


def test_a_project_manager_gets_their_projects_and_their_suggestions(pilot, member_client, org_id, pg_conn, member_user):
    project = _project(pg_conn, org_id)
    other = _project(pg_conn, org_id, "Billing")
    assert member_client.get(f"/orgs/{org_id}/today", follow_redirects=False).status_code == 303
    member_client.post(f"/orgs/{org_id}/pilot-setup/role",
                       data={"work_role": "project_manager", "project_ids": [project]}, follow_redirects=False)
    # A member isn't asked for sources; the Owner is.
    assert member_client.get(f"/orgs/{org_id}/today", follow_redirects=False).status_code == 200
    scope = resolve_today_scope(pg_conn, org_id, member_user["id"], is_owner=False, can_access_portfolio=True)
    assert scope["role"] == "project_manager" and scope["focus"] == "my_projects"
    assert scope["project_ids"] == [project] and other not in scope["project_ids"]
    assert shows_per_source(scope)


def test_a_leader_leads_with_the_portfolio(pilot, pg_conn, org_id, member_user):
    project = _project(pg_conn, org_id)
    pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "leader", may_lead=True)
    pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, 'member')",
                    (project, member_user["id"]))
    scope = resolve_today_scope(pg_conn, org_id, member_user["id"], is_owner=False, can_access_portfolio=True)
    assert scope["focus"] == "portfolio" and scope["project_ids"] is None and not shows_per_source(scope)


def test_only_chosen_sources_can_be_connected(pilot, client, org_id, pg_conn, test_user):
    pilot_setup.set_work_role(pg_conn, org_id, test_user["id"], "leader", may_lead=True)
    pilot_setup.set_sources(pg_conn, org_id, ["slack", "jira"])
    refused = client.get(f"/orgs/{org_id}/sources/kantata/connect", follow_redirects=False)
    assert refused.status_code == 403 and "isn't one of this pilot's sources" in refused.text
    assert pilot_setup.blocked_source(pg_conn, f"/orgs/{org_id}/sources/jira/connect", test_user["id"]) is None
    # A person's own account sign-in follows their pilot organization's choice.
    assert pilot_setup.blocked_source(pg_conn, "/account/connect/google", test_user["id"]).label == "Google Workspace"
    pilot_setup.set_sources(pg_conn, org_id, ["slack", "google_workspace"])
    assert pilot_setup.blocked_source(pg_conn, "/account/connect/google", test_user["id"]) is None
    # Meeting transcripts never count against the choice.
    assert pilot_setup.source_for_path(f"/orgs/{org_id}/meetings/connect-microsoft") is None


def test_organizations_that_arent_pilots_are_unaffected(monkeypatch, client, org_id, pg_conn):
    monkeypatch.setattr(settings, "pilot_setup", True)
    pg_conn.execute("UPDATE orgs SET is_pilot = false WHERE id = %s", (org_id,))
    assert pilot_setup.setup_step(pg_conn, org_id, "00000000-0000-0000-0000-000000000000", is_owner=True) is None


def _owner_done(pg_conn, org_id, user_id, sources=("slack", "microsoft_365")):
    pilot_setup.set_work_role(pg_conn, org_id, user_id, "leader", may_lead=True)
    pilot_setup.set_sources(pg_conn, org_id, list(sources))
    pilot_setup.set_meeting_tools(pg_conn, org_id, ["zoom"], participants_told=True)
    pilot_setup.set_outcome(pg_conn, org_id, "Launch Portal 2.0", None, [])


def test_coverage_names_what_ondatrace_cant_see(pilot, client, org_id, pg_conn, test_user, member_user):
    _owner_done(pg_conn, org_id, test_user["id"])
    _project(pg_conn, org_id, "Billing")
    gaps = pilot_setup.coverage(pg_conn, org_id)["gaps"]
    assert "Nobody has connected Slack yet." in gaps
    assert f"{test_user['email']} hasn't connected Microsoft 365." in gaps
    assert f"{member_user['email']} hasn't said whether they lead the portfolio or manage projects." in gaps
    assert any(g.startswith("Billing has no project manager") for g in gaps)
    assert f"{test_user['email']} hasn't connected Zoom, so their meetings aren't read." in gaps
    # The Owner sees it on Sources.
    assert "What Ondatrace can't see yet" in client.get(f"/orgs/{org_id}/sources").text

    pg_conn.execute("INSERT INTO org_connectors (org_id, connector_type, category, enabled) VALUES (%s, 'slack_signal', 'signal', true)",
                    (org_id,))
    assert "Nobody has connected Slack yet." not in pilot_setup.coverage(pg_conn, org_id)["gaps"]


def test_a_member_doesnt_see_who_has_connected_what(pilot, member_client, org_id, pg_conn, member_user):
    pilot_setup.set_sources(pg_conn, org_id, ["slack"])
    pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "project_manager")
    assert "can't see yet" not in member_client.get(f"/orgs/{org_id}/sources").text
    page = member_client.get(f"/orgs/{org_id}/settings").text
    assert f"/orgs/{org_id}/members" not in page and "Your role here" in page


def test_settings_shows_role_outcome_and_the_owners_links(pilot, client, org_id, pg_conn, test_user):
    _owner_done(pg_conn, org_id, test_user["id"])
    page = client.get(f"/orgs/{org_id}/settings").text
    assert "Launch Portal 2.0" in page and f"/orgs/{org_id}/members" in page and "pilot-setup?change=sources" in page
    changed = client.post(f"/orgs/{org_id}/pilot-setup/role",
                          data={"work_role": "project_manager", "next": f"/orgs/{org_id}/settings?saved=role"},
                          follow_redirects=False)
    assert changed.headers["location"] == f"/orgs/{org_id}/settings?saved=role"
    assert "Saved." in client.get(changed.headers["location"]).text
    assert pilot_setup.work_role(pg_conn, org_id, test_user["id"]) == "project_manager"


def test_the_menu_has_four_destinations_and_no_sources(client, org_id):
    html = client.get(f"/orgs/{org_id}/today").text
    menu = html[html.index('aria-label="Organization"'):html.index("</nav>", html.index('aria-label="Organization"'))]
    for href in ("/today", "/projects", "/today/history", "/settings"):
        assert f'href="/orgs/{org_id}{href}"' in menu, href
    assert "Sources" not in menu   # tools connect in the person's Claude
    assert "Long-term memory" not in menu   # under History, shown only while you're there
    history = client.get(f"/orgs/{org_id}/decisions").text
    assert "Long-term memory" in history[history.index('aria-label="Organization"'):]


def test_a_member_limited_to_their_projects_cant_add_more_themselves(pilot, member_client, org_id, pg_conn, member_user):
    mine, other = _project(pg_conn, org_id, "Mine"), _project(pg_conn, org_id, "Not mine")
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s",
                    (org_id, member_user["id"]))
    pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, 'manager')",
                    (mine, member_user["id"]))
    assert "Not mine" not in member_client.get(f"/orgs/{org_id}/pilot-setup").text
    member_client.post(f"/orgs/{org_id}/pilot-setup/role",
                       data={"work_role": "project_manager", "project_ids": [other]}, follow_redirects=False)
    scope = resolve_today_scope(pg_conn, org_id, member_user["id"], is_owner=False, can_access_portfolio=False)
    assert scope["restricted"] and scope["project_ids"] == [mine]


def test_manual_refresh_of_an_existing_unchosen_mail_account_never_refreshes_tokens(
        pilot, client, pg_conn, org_id, test_user, fake_email_client):
    from pmo_agents.email_sync import tools as email
    _owner_done(pg_conn, org_id, test_user["id"], sources=("jira",))
    connection = email.create_connection(pg_conn, test_user["id"], "microsoft",
        {"access_token": "old", "refresh_token": "saved", "expires_in": -10}, "pm@example.com")
    response = client.post(f"/orgs/{org_id}/email/{connection}/sync-signal", follow_redirects=False)
    assert response.status_code == 403
    assert fake_email_client.refresh_calls == []
    assert email.fetch_connection(pg_conn, test_user["id"], connection)["access_token"] == "old"


def test_setup_shows_the_owners_progress_without_the_menu(pilot, client, org_id):
    page = client.get(f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today").text
    assert "step 1 of 4" in page and 'class="rail"' not in page
    empty = client.post(f"/orgs/{org_id}/pilot-setup/role", data={"work_role": "leader"}, follow_redirects=False)
    sources = client.post(f"/orgs/{org_id}/pilot-setup/sources", data={}, follow_redirects=False).text
    assert empty.status_code == 303 and sources.count("Choose at least one source.") == 1


def test_pilot_can_choose_all_supported_sources(pilot, client, pg_conn, org_id):
    keys = list(pilot_setup.SOURCES)
    assert len(keys) > 3
    client.post(f"/orgs/{org_id}/pilot-setup/role", data={"work_role": "leader"}, follow_redirects=False)
    page = client.get(f"/orgs/{org_id}/pilot-setup").text
    assert "Select all" in page and "There is no source limit" in page and "data-max=" not in page
    response = client.post(f"/orgs/{org_id}/pilot-setup/sources", data={"sources": keys}, follow_redirects=False)
    assert response.status_code == 303
    assert pilot_setup.chosen_sources(pg_conn, org_id) == keys


def test_old_accounts_link_leads_to_unlimited_source_selection(pilot, client, pg_conn, org_id, test_user):
    _owner_done(pg_conn, org_id, test_user["id"], sources=("slack", "jira", "teams"))
    page = client.get("/account/connections")
    assert page.url.path == f"/orgs/{org_id}/sources"
    assert "There is no source limit" in page.text
    choice = client.get(f"/orgs/{org_id}/pilot-setup?change=sources")
    assert "Select all" in choice.text and "data-max=" not in choice.text
    saved = client.post(f"/orgs/{org_id}/pilot-setup/sources",
                        data={"sources": list(pilot_setup.SOURCES)}, follow_redirects=False)
    assert saved.status_code == 303
    assert pilot_setup.chosen_sources(pg_conn, org_id) == list(pilot_setup.SOURCES)
    assert pilot_setup.blocked_source(pg_conn, "/account/connect/google", test_user["id"]) is None
    assert pilot_setup.blocked_source(pg_conn, "/account/connect/microsoft", test_user["id"]) is None


def test_a_member_has_one_question_and_no_step_count(pilot, member_client, org_id):
    page = member_client.get(f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today").text
    assert "What do you do here?" in page and "of 4" not in page


def test_today_asks_each_person_to_connect_where_they_meet(pilot, client, org_id, pg_conn, test_user):
    pg_conn.execute("UPDATE orgs SET pilot_sources = %s, pilot_meeting_tools = %s, meeting_analysis_enabled = true, "
                    "pilot_outcome = %s WHERE id = %s",
                    (["jira"], ["zoom", "teams"], '{"outcome": "Ship it"}', org_id))
    pg_conn.execute("UPDATE user_orgs SET work_role = 'leader' WHERE org_id = %s", (org_id,))
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Connect Zoom or Microsoft Teams so Ondatrace can read your meetings." in page
    assert "Connect Jira so it" in page


def test_sources_offers_only_the_pilots_choices(pilot, client, org_id, pg_conn):
    pg_conn.execute("UPDATE orgs SET pilot_sources = %s, pilot_meeting_tools = %s, pilot_outcome = %s WHERE id = %s",
                    (["slack", "microsoft_365"], ["zoom"], '{"outcome": "Ship it"}', org_id))
    pg_conn.execute("UPDATE user_orgs SET work_role = 'leader' WHERE org_id = %s", (org_id,))
    page = client.get(f"/orgs/{org_id}/sources").text
    assert "Kantata" not in page.split("Connections")[1] and "Microsoft 365</b>" in page


def _set_up_pilot(pg_conn, org_id, sources):
    pg_conn.execute("UPDATE orgs SET pilot_sources = %s, pilot_meeting_tools = %s, meeting_analysis_enabled = true, "
                    "pilot_outcome = %s WHERE id = %s", (sources, ["zoom"], '{"outcome": "Ship it"}', org_id))


def test_a_pm_is_only_asked_to_connect_their_own_accounts(pilot, member_client, org_id, pg_conn, member_user):
    _set_up_pilot(pg_conn, org_id, ["slack", "jira", "microsoft_365"])
    pg_conn.execute("UPDATE user_orgs SET work_role = 'project_manager' WHERE user_id = %s", (member_user["id"],))
    page = member_client.get(f"/orgs/{org_id}/today").text
    assert "Connect Slack, Jira or Microsoft 365" not in page
    assert "Connect your own Microsoft 365" in page
    assert "not set as running any project yet" in page


def test_a_pm_running_a_project_isnt_told_they_have_none(pilot, member_client, org_id, pg_conn, member_user):
    _set_up_pilot(pg_conn, org_id, ["jira"])
    project = _project(pg_conn, org_id)
    pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, 'manager')",
                    (project, member_user["id"]))
    pg_conn.execute("UPDATE user_orgs SET work_role = 'project_manager' WHERE user_id = %s", (member_user["id"],))
    assert "not set as running any project" not in member_client.get(f"/orgs/{org_id}/today").text


def test_members_shows_what_each_person_works_as(client, org_id, pg_conn, member_user):
    pg_conn.execute("UPDATE user_orgs SET work_role = 'project_manager' WHERE user_id = %s", (member_user["id"],))
    page = client.get(f"/orgs/{org_id}/members").text
    assert "Works as" in page and "Project manager" in page


def test_only_the_owner_makes_someone_a_leader(pilot, member_client, pg_conn, org_id, member_user):
    """Leaders see takeaways from project managers' own email and meetings, so choosing leader is a
    request the Owner confirms; until then the person works as a project manager."""
    member_client.post(f"/orgs/{org_id}/pilot-setup/role",
                       data={"work_role": "leader", "next": f"/orgs/{org_id}/settings?saved=role"}, follow_redirects=False)
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) == "project_manager"
    assert [r["email"] for r in pilot_setup.leader_requests(pg_conn, org_id)] == [member_user["email"]]
    assert "asked to confirm you as a leader" in member_client.get(f"/orgs/{org_id}/settings").text
    refused = member_client.post(f"/orgs/{org_id}/members/{member_user['id']}/work-role",
                                 data={"work_role": "leader"}, follow_redirects=False)
    assert refused.status_code in (303, 403) and pilot_setup.work_role(pg_conn, org_id, member_user["id"]) == "project_manager"


def test_the_owner_confirms_a_leader_and_it_is_recorded(pilot, client, pg_conn, org_id, test_user, member_user):
    _owner_done(pg_conn, org_id, test_user["id"])
    pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "leader")   # asks
    assert member_user["email"] in client.get(f"/orgs/{org_id}/today").text   # the Owner is told
    client.post(f"/orgs/{org_id}/members/{member_user['id']}/work-role", data={"work_role": "leader"}, follow_redirects=False)
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) == "leader"
    assert pilot_setup.leader_requests(pg_conn, org_id) == []
    events = [r["event_type"] for r in pg_conn.execute(
        "SELECT event_type FROM org_membership_events WHERE org_id = %s AND subject_user_id = %s", (org_id, member_user["id"]))]
    assert events == ["leader_granted"]
    # A confirmed leader keeps the role when saving it again themselves.
    assert pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "leader") == "leader"



def test_the_owner_can_say_they_only_administer_the_account(pilot, client, org_id, pg_conn, test_user):
    """Whoever sets the account up may not run or oversee projects: they can say so, pick no projects, get no leader
    access, and still finish the Owner's setup steps."""
    project = _project(pg_conn, org_id)
    page = client.get(f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today").text
    assert "You manage this account. Do you also oversee or run projects?" in page
    assert "Neither — I only manage the account" in page and page.index("Project manager") < page.index("Neither")
    after = client.post(f"/orgs/{org_id}/pilot-setup/role",
                        data={"work_role": "admin", "project_ids": [project], "next": f"/orgs/{org_id}/today"},
                        follow_redirects=False)
    assert "Choose this pilot's sources" in client.get(after.headers["location"]).text
    assert pilot_setup.work_role(pg_conn, org_id, test_user["id"]) == "admin"
    assert not pg_conn.execute("SELECT 1 FROM project_members WHERE user_id = %s", (test_user["id"],)).fetchone()
    scope = resolve_today_scope(pg_conn, org_id, test_user["id"], is_owner=True, can_access_portfolio=True)
    assert scope["focus"] == "portfolio" and scope["role"] == "admin"
    _finish_owner_setup(pg_conn, org_id)
    assert 'value="admin" required checked' in client.get(f"/orgs/{org_id}/settings").text


def test_a_plain_member_is_not_offered_account_admin_and_cannot_post_it(pilot, member_client, org_id, pg_conn, member_user):
    page = member_client.get(f"/orgs/{org_id}/pilot-setup?next=/orgs/{org_id}/today").text
    assert "What do you do here?" in page and "only manage the account" not in page and "You manage this account" not in page
    refused = member_client.post(f"/orgs/{org_id}/pilot-setup/role", data={"work_role": "admin"}, follow_redirects=False)
    assert refused.status_code == 400
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) is None


def test_the_owner_sets_account_admin_only_for_an_owner_or_admin_on_members(pilot, client, org_id, pg_conn, member_user):
    owner = str(pg_conn.execute("SELECT user_id FROM user_orgs WHERE org_id = %s AND is_owner", (org_id,)).fetchone()["user_id"])
    pilot_setup.set_work_role(pg_conn, org_id, owner, "admin")
    _finish_owner_setup(pg_conn, org_id)
    refused = client.post(f"/orgs/{org_id}/members/{member_user['id']}/work-role", data={"work_role": "admin"},
                          follow_redirects=False)
    assert "error=" in refused.headers["location"]
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) != "admin"
    pg_conn.execute("UPDATE user_orgs SET is_admin = true WHERE org_id = %s AND user_id = %s", (org_id, member_user["id"]))
    client.post(f"/orgs/{org_id}/members/{member_user['id']}/work-role", data={"work_role": "admin"}, follow_redirects=False)
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) == "admin"


def _finish_owner_setup(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET pilot_sources = ARRAY['slack'], pilot_meeting_tools = ARRAY['zoom'], "
                    "pilot_outcome = '{\"outcome\": \"Launch\"}'::jsonb WHERE id = %s", (org_id,))


def test_answering_the_role_question_never_makes_anyone_an_owner_or_admin(pilot, member_client, org_id, pg_conn, member_user):
    for role in ("leader", "project_manager", "admin"):
        member_client.post(f"/orgs/{org_id}/pilot-setup/role", data={"work_role": role}, follow_redirects=False)
        row = pg_conn.execute("SELECT is_owner, is_admin FROM user_orgs WHERE org_id = %s AND user_id = %s",
                              (org_id, member_user["id"])).fetchone()
        assert not row["is_owner"] and not row["is_admin"]


def test_an_owner_who_runs_projects_answers_project_manager_and_keeps_owner(pilot, client, org_id, pg_conn, test_user):
    project = _project(pg_conn, org_id)
    client.post(f"/orgs/{org_id}/pilot-setup/role", data={"work_role": "project_manager", "project_ids": [project]},
                follow_redirects=False)
    row = pg_conn.execute("SELECT is_owner, work_role FROM user_orgs WHERE org_id = %s AND user_id = %s",
                          (org_id, test_user["id"])).fetchone()
    assert row["is_owner"] and row["work_role"] == "project_manager"
    assert pg_conn.execute("SELECT 1 FROM project_members WHERE user_id = %s AND project_id = %s",
                           (test_user["id"], project)).fetchone()


def test_losing_admin_clears_only_manages_the_account_and_they_are_asked_again(pilot, client, org_id, pg_conn, member_user):
    from webapp import queries
    queries.set_org_member_admin_flag(pg_conn, org_id, member_user["id"], True)
    pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "admin")
    queries.set_org_member_admin_flag(pg_conn, org_id, member_user["id"], False)
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) is None
    assert pilot_setup.setup_step(pg_conn, org_id, member_user["id"], is_owner=False) == "role"


def test_a_project_manager_keeps_their_role_when_admin_is_removed(pilot, pg_conn, org_id, member_user):
    from webapp import queries
    queries.set_org_member_admin_flag(pg_conn, org_id, member_user["id"], True)
    pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "project_manager")
    queries.set_org_member_admin_flag(pg_conn, org_id, member_user["id"], False)
    assert pilot_setup.work_role(pg_conn, org_id, member_user["id"]) == "project_manager"


def test_no_caller_can_grant_only_manages_the_account_to_a_plain_member(pilot, pg_conn, org_id, member_user):
    with pytest.raises(ValueError, match="Only an Owner or Admin"):
        pilot_setup.set_work_role(pg_conn, org_id, member_user["id"], "admin", may_lead=True)


def test_every_role_has_a_short_name_and_the_report_counts_each():
    assert set(pilot_setup.ROLE_NAMES) == set(pilot_setup.WORK_ROLES) | {pilot_setup.ADMIN_ROLE}
