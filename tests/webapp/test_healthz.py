def test_healthz_checks_web_and_database(anon_client):
    resp = anon_client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
