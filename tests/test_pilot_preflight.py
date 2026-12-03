"""The pilot preflight blocks a launch that would show partners simulated findings."""

import importlib.util
from pathlib import Path

import pytest

from pmo_agents.config import settings


def _preflight():
    path = Path(__file__).resolve().parents[1] / "scripts" / "pilot_preflight.py"
    spec = importlib.util.spec_from_file_location("pilot_preflight", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_simulated_ai_fails_the_preflight(monkeypatch, capsys):
    monkeypatch.setattr(settings, "ai_main_model", "simulated:rules")
    monkeypatch.setattr(settings, "ai_light_model", "simulated:rules")
    assert _preflight().main([]) == 1
    assert "[FAIL] AI is simulated" in capsys.readouterr().out


def test_real_models_pass_that_check(monkeypatch, capsys):
    _preflight().main([])
    assert "[PASS] Real AI models are configured" in capsys.readouterr().out


def test_stage_routing_is_checked(monkeypatch, capsys):
    monkeypatch.setattr(settings, "openai_api_key", None)
    monkeypatch.setattr(settings, "ai_stage_models", {"classification": "openai:gpt-6-luna",
                                                      "portfolio_reasoning": "anthropic:claude-opus-5-5",
                                                      "industry_watch": "openai:gpt-6-luna",
                                                      "digest": "anthropic:claude-unpriced",
                                                      "sorting": "openai:gpt-6-luna"})
    failures = []
    _preflight()._check_routing(failures)
    out = capsys.readouterr().out
    assert "portfolio_reasoning -> anthropic:claude-opus-5-5" in out
    assert any("unknown stages ['sorting']" in f for f in failures)
    assert any("anthropic:claude-unpriced" in f for f in failures)
    assert any("OPENAI_API_KEY is missing" in f for f in failures)
    assert any("Industry watch is routed to OpenAI" in f for f in failures)

    monkeypatch.setattr(settings, "openai_api_key", "k")
    monkeypatch.setattr(settings, "ai_stage_models", {"classification": "openai:gpt-6-luna",
                                                      "portfolio_reasoning": "anthropic:claude-opus-5-5"})
    failures = []
    _preflight()._check_routing(failures)
    assert failures == []


def test_ai_off_needs_no_key_or_routing_and_never_enables_analysis(monkeypatch, capsys):
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "ai_main_model", "simulated:rules")
    module = _preflight()
    def forbidden(*args):
        raise AssertionError("Disabled server AI must not require provider configuration")
    monkeypatch.setattr(module, "_check_routing", forbidden)
    failures = []
    module._check_ai_mode(failures)
    assert failures == [] and settings.server_ai_enabled is False
    out = capsys.readouterr().out
    assert "Server-funded AI is disabled" in out and "not unattended" in out
    assert all("real AI on" not in item for item in module.MANUAL_CHECKS)


@pytest.mark.parametrize("primary,backup,portal,expect_failure", [
    ("primary@example.com", "backup@example.com", "https://support.example.com", False),
    ("primary@example.com", "PRIMARY@example.com", "https://support.example.com", True),
    ("bad", "backup@example.com", "https://support.example.com", True),
    ("primary@example.com", "backup@example.com", "javascript:alert(1)", True),
    ("primary@example.com", "backup@example.com", "https://app.example.com/support", True),
])
def test_support_contacts_are_valid_distinct_and_available_during_outage(monkeypatch, primary, backup, portal, expect_failure):
    monkeypatch.setattr(settings, "support_email", "")
    monkeypatch.setattr(settings, "app_base_url", "https://app.example.com")
    monkeypatch.setattr(settings, "support_portal_url", portal)
    monkeypatch.setattr(settings, "support_primary_email", primary)
    monkeypatch.setattr(settings, "support_backup_email", backup)
    failures = []
    _preflight()._check_support_contacts(failures)
    assert bool(failures) == expect_failure
