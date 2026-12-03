def test_setting_dark_theme_sets_cookie_and_redirects(client):
    resp = client.post("/theme", data={"theme": "dark", "next": "/orgs"})
    assert resp.status_code == 200  # follows the redirect
    assert client.cookies.get("theme") == "dark"


def test_page_renders_data_theme_attribute_from_cookie(client):
    client.post("/theme", data={"theme": "dark", "next": "/orgs"})
    resp = client.get("/orgs")
    assert 'data-theme="dark"' in resp.text


def test_default_theme_is_light_with_no_cookie(client):
    resp = client.get("/orgs")
    assert 'data-theme="light"' in resp.text


def test_switching_back_to_light_clears_cookie(client):
    client.post("/theme", data={"theme": "dark", "next": "/orgs"})
    resp = client.post("/theme", data={"theme": "light", "next": "/orgs"})
    assert resp.status_code == 200
    assert client.cookies.get("theme") is None
