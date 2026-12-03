"""Today's analysis status and "Refresh analysis", and the Automation page's analysis schedule."""

from datetime import time

from pmo_agents import analysis_window, llm_router


def _automation(pg_conn, org_id, on=True):
    pg_conn.execute("UPDATE orgs SET automation_enabled = %s WHERE id = %s", (on, org_id))


def _make_admin(pg_conn, member_user, org_id):
    pg_conn.execute("UPDATE user_orgs SET is_admin = true WHERE user_id = %s AND org_id = %s",
                    (member_user["id"], org_id))


def test_today_shows_the_schedule_and_a_priced_refresh_beside_the_free_check(client, pg_conn, org_id, monkeypatch):
    _automation(pg_conn, org_id)
    monkeypatch.setattr(llm_router, "simulated", lambda: False)
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Check for updates" in page and "Not analyzed yet" in page
    assert "Refresh analysis (about $" in page
    assert '"Check for updates" is free' in page and "to your organization's AI cost" in page
    assert "AI calls left today" in page


def test_simulated_mode_says_a_refresh_is_free(client, pg_conn, org_id, monkeypatch):
    _automation(pg_conn, org_id)
    monkeypatch.setattr(llm_router, "simulated", lambda: True)
    assert "a refresh costs nothing" in client.get(f"/orgs/{org_id}/today").text


def test_members_cannot_refresh_until_an_admin_allows_it(member_client, pg_conn, org_id):
    _automation(pg_conn, org_id)
    page = member_client.get(f"/orgs/{org_id}/today").text
    assert "Not analyzed yet" in page and "Refresh analysis" not in page
    assert member_client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False).status_code == 403
    assert analysis_window.open_window(pg_conn, org_id) is None

    pg_conn.execute("UPDATE orgs SET member_refresh_enabled = true WHERE id = %s", (org_id,))
    assert "Refresh analysis" in member_client.get(f"/orgs/{org_id}/today").text
    assert member_client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False).status_code == 303
    assert analysis_window.open_window(pg_conn, org_id)["kind"] == "refresh"


def test_refresh_opens_a_window_and_a_second_press_joins_it(client, pg_conn, org_id):
    _automation(pg_conn, org_id)
    first = client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False)
    assert first.status_code == 303 and "Refreshing" in client.get(first.headers["location"]).text
    window = analysis_window.open_window(pg_conn, org_id)
    assert window["kind"] == "refresh" and window["estimate"] is not None and window["requested_by"] is not None
    second = client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False)
    assert "already running" in client.get(second.headers["location"]).text
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Analyzing now" in page and "Refresh analysis" not in page


def test_refresh_does_nothing_with_automation_off(client, pg_conn, org_id):
    _automation(pg_conn, org_id, on=False)
    response = client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False)
    assert "Automatic analysis is off" in client.get(response.headers["location"]).text
    assert analysis_window.open_window(pg_conn, org_id) is None


def test_the_automation_page_explains_the_schedule_and_its_costs(client, org_id):
    page = client.get(f"/orgs/{org_id}/automation").text
    for text in ("All day, at no AI cost", "At your analysis time", "Why you might analyze more often",
                 "Once a day", "Twice a day", "Every 30 minutes", "more a month",
                 "Let everyone refresh the analysis", 'value="17:00"', 'value="07:00"'):
        assert text in page, text


def test_owner_sets_the_schedule_and_member_refresh(client, pg_conn, org_id):
    client.post(f"/orgs/{org_id}/automation/analysis", data={"mode": "daily", "at": "18:30", "morning": "07:00"})
    s = analysis_window.org_settings(pg_conn, org_id)
    assert s["time"] == time(18, 30) and s["member_refresh"] is False
    client.post(f"/orgs/{org_id}/automation/analysis",
                data={"mode": "twice_daily", "at": "17:00", "morning": "06:30", "member_refresh": "true"})
    s = analysis_window.org_settings(pg_conn, org_id)
    assert (s["mode"], s["morning_time"], s["member_refresh"]) == ("twice_daily", time(6, 30), True)
    bad = client.post(f"/orgs/{org_id}/automation/analysis", data={"mode": "daily", "at": "late"},
                      follow_redirects=False)
    assert "error=" in bad.headers["location"]
    backwards = client.post(f"/orgs/{org_id}/automation/analysis",
                            data={"mode": "twice_daily", "at": "07:00", "morning": "17:00"}, follow_redirects=False)
    assert "error=" in backwards.headers["location"]


def test_admins_choose_the_schedule_but_owner_controls_stay_owner_only(member_client, pg_conn, member_user, org_id):
    _make_admin(pg_conn, member_user, org_id)
    page = member_client.get(f"/orgs/{org_id}/automation").text
    assert "How often Ondatrace analyzes" in page and "Only an Owner can turn automation" in page
    assert "/automation/toggle" not in page
    member_client.post(f"/orgs/{org_id}/automation/analysis", data={"mode": "continuous", "at": "17:00"})
    assert analysis_window.org_settings(pg_conn, org_id)["mode"] == "continuous"
    assert member_client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "false"},
                              follow_redirects=False).status_code == 403


def test_members_cannot_change_the_schedule(member_client, pg_conn, org_id):
    response = member_client.post(f"/orgs/{org_id}/automation/analysis", data={"mode": "continuous", "at": "17:00"},
                                  follow_redirects=False)
    assert response.status_code == 403
    assert analysis_window.org_settings(pg_conn, org_id)["mode"] == "daily"


def test_no_refresh_or_cost_when_the_persons_claude_does_the_analysis(client, pg_conn, org_id, monkeypatch):
    from pmo_agents.config import settings
    _automation(pg_conn, org_id)
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    monkeypatch.setattr(llm_router, "simulated", lambda: False)
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Check for updates" in page and "Your Claude does the analysis" in page
    for gone in ("Refresh analysis", "AI cost", "AI calls left", "Next analysis at", "Not analyzed yet"):
        assert gone not in page, gone
    typed = client.post(f"/orgs/{org_id}/today/analysis/refresh", follow_redirects=False)
    assert typed.status_code == 303 and analysis_window.open_window(pg_conn, org_id) is None
