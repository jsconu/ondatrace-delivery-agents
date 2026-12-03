"""Connecting Zoom, Webex and Google Meet from the Meetings page (webapp/routes/meeting_platforms.py)."""

from pmo_agents.config import settings


def test_connecting_needs_transcripts_turned_on_first(client, org_id, monkeypatch):
    monkeypatch.setattr(settings, "zoom_client_id", "id")
    monkeypatch.setattr(settings, "zoom_client_secret", "secret")
    off = client.get(f"/orgs/{org_id}/meetings/connect/zoom", follow_redirects=False)
    assert "turn%20meeting%20transcripts%20on" in off.headers["location"]
    client.post(f"/orgs/{org_id}/meetings/settings", data={"enabled": "true"})
    on = client.get(f"/orgs/{org_id}/meetings/connect/zoom", follow_redirects=False)
    assert on.headers["location"].startswith("https://zoom.us/oauth/authorize?")
    assert client.get(f"/orgs/{org_id}/meetings/connect/skype", follow_redirects=False).status_code == 404
