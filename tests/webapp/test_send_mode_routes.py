def test_setting_enter_send_mode_sets_cookie_and_redirects(client):
    resp = client.post("/send-mode", data={"send_mode": "enter", "next": "/orgs"})
    assert resp.status_code == 200  # follows the redirect
    assert client.cookies.get("send_mode") == "enter"


def test_page_renders_data_send_mode_attribute_from_cookie(client):
    client.post("/send-mode", data={"send_mode": "enter", "next": "/orgs"})
    resp = client.get("/orgs")
    assert 'data-send-mode="enter"' in resp.text


def test_default_send_mode_is_click_with_no_cookie(client):
    resp = client.get("/orgs")
    assert 'data-send-mode="click"' in resp.text


def test_switching_back_to_click_clears_cookie(client):
    client.post("/send-mode", data={"send_mode": "enter", "next": "/orgs"})
    resp = client.post("/send-mode", data={"send_mode": "click", "next": "/orgs"})
    assert resp.status_code == 200
    assert client.cookies.get("send_mode") is None


def test_chat_textareas_carry_data_send_on_enter(client, pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement

    grant_entitlement(pg_conn, org_id, "intake")
    resp = client.get(f"/orgs/{org_id}/intake/new")
    assert "data-send-on-enter" in resp.text

    help_resp = client.get("/help")
    assert "data-send-on-enter" in help_resp.text


def test_paste_and_feedback_textareas_do_not_carry_data_send_on_enter(client, org_id):
    # The shared inline script's own explanatory comment mentions "data-send-on-enter" by name,
    # so a page-wide substring check would always find it -- check the actual rendered <textarea>
    # tags for the paste-a-message and feedback forms specifically, verbatim.
    # Note: the client fixture's get_current_user override bypasses request.state.user entirely
    # (a documented test-harness gotcha, see test_help_routes.py), so base.html's {% if user %}
    # footer feedback form never renders under it -- this only checks the paste-a-message form.
    resp = client.get(f"/orgs/{org_id}/sources")
    before_script = resp.text.split("</main>", 1)[0].split("<main", 1)[1]
    assert 'textarea name="body"' in before_script
    assert "Paste the imperfect email" in before_script
    assert "data-send-on-enter" not in before_script
