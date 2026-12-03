"""Website visit counts without cookies: the homepage beacon, the public app pages, the signup steps and
the operator dashboard section (webapp/routes/site_visits.py, pmo_agents/analytics/site_visits.py)."""

import pytest

from pmo_agents.analytics import site_visits
from pmo_agents.config import settings
from tests.webapp.test_admin_analytics_routes import operator_client  # noqa: F401

BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148 Safari/604.1"


@pytest.fixture
def signup_open(monkeypatch):
    monkeypatch.setattr(settings, "signup_lite_enabled", True)
    monkeypatch.setattr(settings, "signup_enabled", False)
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", False)


def _rows(pg_conn, **where):
    sql = "SELECT * FROM site_visits"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = %({k})s" for k in where)
    return pg_conn.execute(sql + " ORDER BY id", where).fetchall()


def _beacon(client, body, origin="https://ondatrace.com", ua=BROWSER):
    return client.post("/site-visit", content=body, headers={
        "origin": origin, "user-agent": ua, "content-type": "text/plain;charset=UTF-8"})


def test_homepage_beacon_records_a_visit_without_cookies(anon_client, pg_conn):
    resp = _beacon(anon_client, '{"p":"/agent/?x=1","r":"https://www.linkedin.com/feed/123?y=2","us":"linkedin"}')
    assert resp.status_code == 204
    assert "set-cookie" not in resp.headers
    [row] = _rows(pg_conn, site="home")
    assert row["path"] == "/agent/"
    assert row["referrer_host"] == "www.linkedin.com"  # only the site, never its path or query
    assert row["utm_source"] == "linkedin"
    assert row["device"] == "desktop"
    assert len(row["visitor"]) == 16


def test_beacon_from_another_site_bots_and_junk_record_nothing(anon_client, pg_conn):
    _beacon(anon_client, '{"p":"/"}', origin="https://evil.example")
    _beacon(anon_client, '{"p":"/"}', ua="Googlebot/2.1 (+http://www.google.com/bot.html)")
    _beacon(anon_client, "not json")
    _beacon(anon_client, '{"p":"no-slash"}')
    _beacon(anon_client, "x" * 5000)
    assert _rows(pg_conn) == []


def test_the_same_browser_gets_the_same_daily_code_on_both_sites(anon_client, pg_conn, signup_open):
    _beacon(anon_client, '{"p":"/"}')
    anon_client.get("/signup?ref=home-hero&utm_source=newsletter", headers={"user-agent": BROWSER})
    home, signup = _rows(pg_conn)
    assert (home["site"], signup["site"], signup["path"]) == ("home", "app", "/signup")
    assert signup["ref"] == "home-hero" and signup["utm_source"] == "newsletter"
    assert home["visitor"] == signup["visitor"]
    _beacon(anon_client, '{"p":"/"}', ua=PHONE)
    assert _rows(pg_conn)[-1]["visitor"] != home["visitor"]
    assert _rows(pg_conn)[-1]["device"] == "mobile"


def test_old_salts_are_deleted(pg_conn):
    pg_conn.execute("INSERT INTO site_visit_salts (day, salt) VALUES (current_date - 5, 'old')")
    site_visits.visitor_code(pg_conn, "1.2.3.4", BROWSER)
    days = [r["day"] for r in pg_conn.execute("SELECT day FROM site_visit_salts").fetchall()]
    assert len(days) == 1


def test_signup_steps_are_counted_with_the_failed_check_only(anon_client, pg_conn, signup_open):
    headers = {"user-agent": BROWSER}
    anon_client.post("/signup", data={"email": "bad", "password": "x", "team_name": "T"}, headers=headers)
    anon_client.post("/signup", data={
        "email": "funnel@example.com", "password": "a-long-password-123", "team_name": "Funnel",
        "accept_terms": "yes"}, headers=headers)
    resp = anon_client.post("/signup", data={
        "email": "funnel@example.com", "password": "a-long-password-123", "team_name": "Funnel",
        "accept_terms": "yes", "accept_privacy": "yes"}, headers=headers)
    assert resp.status_code == 303
    events = [(r["event"], r["detail"]) for r in _rows(pg_conn)]
    assert events == [
        ("signup_submit", None), ("signup_error", "email"),
        ("signup_submit", None), ("signup_error", "privacy"),
        ("signup_submit", None), ("signup_created", None),
    ]
    assert all("funnel@example.com" not in str(r) for r in _rows(pg_conn))


def test_signed_in_app_pages_are_not_counted_here(anon_client, pg_conn):
    anon_client.get("/orgs", headers={"user-agent": BROWSER})
    anon_client.get("/login", headers={"user-agent": BROWSER})
    assert [r["path"] for r in _rows(pg_conn)] == ["/login"]


def test_dashboard_shows_the_funnel(operator_client, pg_conn):  # noqa: F811
    for ua in (BROWSER, PHONE):
        site_visits.record(pg_conn, site="home", path="/", ip="1.1.1.1", user_agent=ua,
                           referrer="https://news.ycombinator.com/item?id=1")
    site_visits.record(pg_conn, site="app", path="/signup", ip="1.1.1.1", user_agent=BROWSER, ref="home-hero")
    site_visits.record(pg_conn, site="app", event="signup_error", path="/signup", ip="1.1.1.1",
                       user_agent=BROWSER, detail="password")
    site_visits.record(pg_conn, site="app", event="signup_created", path="/signup", ip="1.1.1.1",
                       user_agent=BROWSER)
    summary = site_visits.fetch_site_summary(pg_conn)
    assert [s["visitors"] for s in summary["funnel"]] == [1, 0, 1]
    assert [s["via_site"] for s in summary["funnel"]] == [1, 0, 1]
    assert summary["home"]["visitors"] == 2 and summary["home_to_signup"] == 1
    assert summary["sources"][0] == {"source": "news.ycombinator.com", "visitors": 2,
                                     "reached_signup": 1, "signed_up": 1}
    page = operator_client.get("/admin/analytics").text
    assert "Website and signup (since " in page  # every visit is from today, so the window is cut short
    assert "Came through ondatrace.com" in page
    assert "Password too short" in page
    assert "news.ycombinator.com" in page
    assert "home-hero" in page


def test_signups_are_split_by_whether_they_came_through_the_site(pg_conn):
    # Clicked a signup link on the site while a blocker stopped the site's beacon: the referrer still shows it.
    site_visits.record(pg_conn, site="app", path="/signup", ip="2.2.2.2", user_agent=BROWSER,
                       referrer="https://ondatrace.com/", ref="home-top")
    site_visits.record(pg_conn, site="app", event="signup_submit", path="/signup", ip="2.2.2.2", user_agent=BROWSER)
    # The same tagged link, copied into a post and opened from there.
    site_visits.record(pg_conn, site="app", path="/signup", ip="3.3.3.3", user_agent=PHONE,
                       referrer="https://www.linkedin.com/", ref="home-top")
    # An ad that links straight to the signup page.
    site_visits.record(pg_conn, site="app", path="/signup", ip="4.4.4.4", user_agent=PHONE, utm_source="linkedin")
    summary = site_visits.fetch_site_summary(pg_conn)
    opened, sent, created = summary["funnel"]
    assert (opened["visitors"], opened["via_site"], opened["direct"], opened["of_before"]) == (3, 1, 2, None)
    assert (sent["visitors"], sent["via_site"], sent["direct"], sent["of_before"]) == (1, 1, 0, "33%")
    assert (created["visitors"], created["of_before"]) == (0, "0%")
    assert summary["home_to_signup"] == 0  # the beacon never fired, so no site visit to count from
    assert summary["signup_refs"] == [{"ref": "home-top", "on_site": 1, "elsewhere": 1}]


def test_share_of_the_step_before():
    assert site_visits.share(1, 236) == "under 1%"
    assert site_visits.share(0, 236) == "0%"
    assert site_visits.share(1, 3) == "33%"
    assert site_visits.share(1, 0) == "-"


def test_dashboard_renders_with_no_visits(operator_client):  # noqa: F811
    assert "No visits yet." in operator_client.get("/admin/analytics").text


def test_the_owners_own_addresses_are_not_counted(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "site_visits_exclude_ips", "203.0.113.7, 2001:db8:1:2::/64")
    assert not site_visits.record(pg_conn, site="home", path="/", ip="203.0.113.7", user_agent=BROWSER)
    assert not site_visits.record(pg_conn, site="home", path="/", ip="2001:db8:1:2::99", user_agent=BROWSER)
    assert site_visits.record(pg_conn, site="home", path="/", ip="203.0.113.8", user_agent=BROWSER)
    assert len(_rows(pg_conn)) == 1
