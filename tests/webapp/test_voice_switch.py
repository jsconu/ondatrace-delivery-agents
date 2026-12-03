"""Voice help and voice intake are off in this version: the links stay, but they lead to a plain
"not set up" page, and every voice endpoint refuses, so no voice call can be made."""

import pytest

from pmo_agents.config import settings


def test_voice_is_off_by_default():
    assert settings.voice_enabled is False


def test_clicking_talk_instead_says_voice_isnt_set_up(client, org_id):
    assert "Talk instead" in client.get("/help").text
    page = client.get("/help/voice")
    assert page.status_code == 404 and "isn't set up in this version" in page.text and 'href="/help"' in page.text
    intake = client.get(f"/orgs/{org_id}/intake/new/voice")
    assert intake.status_code == 404 and f'href="/orgs/{org_id}/intake/new"' in intake.text


def test_voice_endpoints_refuse_without_calling_anything(client):
    resp = client.post("/help/voice/turn", files={"audio": ("a.webm", b"x", "audio/webm")})
    assert resp.status_code == 404 and "set up in this version" in resp.json()["error"]


def test_it_can_be_switched_back_on(monkeypatch, client):
    monkeypatch.setattr(settings, "voice_enabled", True)
    assert client.get("/help/voice").status_code == 200
