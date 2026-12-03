def test_setting_large_text_size_sets_cookie_and_redirects(client):
    resp = client.post("/text-size", data={"text_size": "large", "next": "/orgs"})
    assert resp.status_code == 200  # follows the redirect
    assert client.cookies.get("text_size") == "large"


def test_page_renders_data_text_size_attribute_from_cookie(client):
    client.post("/text-size", data={"text_size": "large", "next": "/orgs"})
    resp = client.get("/orgs")
    assert 'data-text-size="large"' in resp.text


def test_default_text_size_is_normal_with_no_cookie(client):
    resp = client.get("/orgs")
    assert 'data-text-size="normal"' in resp.text


def test_switching_back_to_normal_clears_cookie(client):
    client.post("/text-size", data={"text_size": "large", "next": "/orgs"})
    resp = client.post("/text-size", data={"text_size": "normal", "next": "/orgs"})
    assert resp.status_code == 200
    assert client.cookies.get("text_size") is None
