"""Installing Ondatrace as an app (webapp/routes/app_install.py): public manifest and service worker,
and the worker caches nothing but its offline page."""

from webapp.routes.app_install import MANIFEST


def test_manifest_is_public_and_installable(anon_client):
    resp = anon_client.get("/manifest.webmanifest")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/manifest+json")
    body = resp.json()
    assert body["display"] == "standalone" and body["start_url"] == "/orgs"
    assert {"192x192", "512x512"} <= {i["sizes"] for i in body["icons"]}


def test_every_icon_exists(anon_client):
    for icon in MANIFEST["icons"]:
        assert anon_client.get(icon["src"]).status_code == 200
    assert anon_client.get("/static/icons/apple-touch-icon.png").status_code == 200


def test_service_worker_is_served_from_the_root_and_only_keeps_the_offline_page(anon_client):
    resp = anon_client.get("/sw.js")
    assert resp.status_code == 200 and "javascript" in resp.headers["content-type"]
    assert "/static/offline.html" in resp.text and resp.text.count("cache.add(") == 1
    assert anon_client.get("/static/offline.html?v=1").status_code == 200


def test_pages_link_the_manifest(anon_client):
    resp = anon_client.get("/login")
    assert 'rel="manifest"' in resp.text and 'navigator.serviceWorker.register("/sw.js")' in resp.text


def test_the_browser_tab_icon_is_the_compass_o(anon_client):
    """The login page (and every page) offers the SVG favicon, matching ondatrace.com, with the PNG as a fallback."""
    page = anon_client.get("/login").text
    assert 'rel="icon" type="image/svg+xml" href="/static/icons/favicon.svg' in page
    assert 'rel="icon" type="image/png" sizes="192x192"' in page
    svg = anon_client.get("/static/icons/favicon.svg")
    assert svg.status_code == 200 and "image/svg+xml" in svg.headers["content-type"]
    assert "Ondatrace compass O" in svg.text and 'M32 14 37 27 50 32 37 37 32 50 27 37 14 32 27 27Z' in svg.text
