"""No page says "Simulated AI" (removed 2026-11-15): findings come from the person's own Claude."""

import pytest

from pmo_agents.config import settings


@pytest.fixture()
def simulated(monkeypatch):
    monkeypatch.setattr(settings, "ai_main_model", "simulated:rules")
    monkeypatch.setattr(settings, "ai_light_model", "simulated:rules")


def test_no_page_says_the_ai_is_simulated(simulated, client, org_id):
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Simulated AI" not in page and "simulated AI" not in page
