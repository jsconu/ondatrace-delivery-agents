"""Pages with no organization in their address (My Docs, calendar, email, account pages) still show the
organization's sidebar, not just "Organizations" (webapp/auth.py::_set_nav_org)."""

import pytest

PERSONAL_PAGES = ["/docs", "/calendar", "/email", "/account/password", "/account/security",
                  "/account/assistants", "/help"]


@pytest.mark.parametrize("path", PERSONAL_PAGES)
def test_personal_pages_keep_the_organization_menu(client, org_id, path):
    page = client.get(path)
    assert page.status_code == 200, path
    assert f'href="/orgs/{org_id}/today"' in page.text and f'href="/orgs/{org_id}/sources"' not in page.text
    assert f'href="/orgs/{org_id}/settings"' in page.text         # organization settings live there


def test_the_menu_follows_the_organization_last_opened(client, pg_conn, org_id, test_user):
    other = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Second', true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, false)", (test_user["id"], other))

    client.get(f"/orgs/{other}/today")
    docs = client.get("/docs").text

    assert f'href="/orgs/{other}/today"' in docs and 'href="/orgs">All organizations' in docs
    assert f'href="/orgs/{other}/members"' not in docs            # a Member there, so no settings


def test_a_member_without_project_access_isnt_offered_projects(member_client, pg_conn, org_id, member_user):
    pg_conn.execute("UPDATE user_orgs SET can_access_projects = false WHERE user_id = %s", (member_user["id"],))
    docs = member_client.get("/docs").text
    assert f'href="/orgs/{org_id}/today"' in docs and f'href="/orgs/{org_id}/projects"' not in docs


def test_organization_pages_offer_all_organizations_to_someone_in_several(client, pg_conn, org_id, test_user):
    """The picker's links used to vanish after the first click: org pages never counted the person's organizations."""
    assert 'href="/orgs">All organizations' not in client.get(f"/orgs/{org_id}/projects").text  # one org: nothing to switch to

    other = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Second', true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, false)", (test_user["id"], other))

    for path in (f"/orgs/{org_id}/projects", f"/orgs/{org_id}/today"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert 'href="/orgs">All organizations' in page.text, path


def test_a_person_in_several_organizations_can_choose_where_their_mail_is_read(client, pg_conn, org_id, test_user):
    other = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot) VALUES ('Second', true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, false)", (test_user["id"], other))
    mail = str(pg_conn.execute("INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') "
                               "RETURNING id", (test_user["id"],)).fetchone()["id"])
    action = f"/orgs/{org_id}/sources/personal/email/{mail}/read-here"

    page = client.get(f"/orgs/{org_id}/sources").text
    assert "choose which one this is read into" in page and action in page

    resp = client.post(action, follow_redirects=False)
    assert resp.status_code == 303
    row = pg_conn.execute("SELECT org_id, chosen_by FROM personal_source_orgs WHERE connection_id = %s", (mail,)).fetchone()
    assert (str(row["org_id"]), str(row["chosen_by"])) == (org_id, str(test_user["id"]))
    assert client.post(f"/orgs/{org_id}/sources/personal/email/00000000-0000-0000-0000-000000000000/read-here",
                       follow_redirects=False).status_code == 404
    assert client.post(f"/orgs/{org_id}/sources/personal/drive/{mail}/read-here", follow_redirects=False).status_code == 404
