"""A browser that opens a page that doesn't exist gets a plain page; API callers still get JSON."""


def test_browser_gets_a_page_for_an_unknown_address(anon_client):
    resp = anon_client.get("/no-such-page", headers={"accept": "text/html"})
    assert resp.status_code == 404
    assert "Page not found" in resp.text


def test_api_callers_still_get_json(anon_client):
    resp = anon_client.get("/no-such-page", headers={"accept": "application/json"})
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not Found"}
