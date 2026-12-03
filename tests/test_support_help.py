"""Public help must work without accounts, private project context or model calls."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pmo_agents.support import product_help
from pmo_agents.config import settings
from webapp.routes.support import router


def test_unknown_question_returns_contact():
    result = product_help("volcano", email="help@example.com")
    assert result["articles"] == []
    assert result["email_url"] == "mailto:help@example.com"
    assert result["ticket_created"] is False


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://example.com",
                                "https://user:secret@example.com", "https://[bad"])
def test_unsafe_support_url_is_hidden(url):
    assert product_help(portal_url=url)["portal_url"] == ""


def test_header_injection_is_not_a_contact():
    assert product_help(email="help@example.com\r\nBcc:x@example.com")["email_url"] == ""


def test_missing_date_help_keeps_review_requirement():
    result = product_help("missing date")
    assert any(a["id"] == "freshness" for a in result["articles"])
    assert "needs review" in str(result)


def test_public_route_escapes_search_without_private_dependencies(monkeypatch):
    monkeypatch.setattr(settings, "support_email", "help@example.com")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        page = client.get("/support", params={"q": "<script>alert(1)</script>"})
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text
    assert "mailto:help@example.com" in page.text
    assert "does not confirm delivery" in page.text


def test_unconfigured_contact_does_not_claim_ticket_or_response_deadline(monkeypatch):
    monkeypatch.setattr(settings, "support_email", "")
    monkeypatch.setattr(settings, "support_portal_url", "")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        page = client.get("/support")
    assert page.status_code == 200
    assert "welcome message" in page.text
    assert "mailto:ondatrace@ondatrace.com?subject=Ondatrace%20access%20question" in page.text
    assert "has not been verified as a staffed support queue" in page.text
    assert "does not create a tracked case" in page.text
    assert "patient information" in page.text
    assert "within 24" not in page.text

def test_configured_support_contact_does_not_display_unverified_fallback(monkeypatch):
    monkeypatch.setattr(settings, "support_email", "help@example.com")
    monkeypatch.setattr(settings, "support_portal_url", "")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        page = client.get("/support")
    assert page.status_code == 200
    assert "mailto:help@example.com" in page.text
    assert "has not been verified as a staffed support queue" not in page.text
    assert "does not confirm delivery" in page.text
