import psycopg
import pytest
from psycopg.rows import dict_row

from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement


@pytest.fixture(autouse=True)
def _disable_csrf_protection(monkeypatch):
    """CSRF protection (webapp/csrf.py) is on by default everywhere real traffic runs. Every
    existing webapp test posts a plain {"field": "value"} dict with no token, and updating ~90
    forms' worth of test call sites for a security property the tests don't actually need to
    prove would be pure busywork -- tests/webapp/test_csrf.py is what proves the real mechanism,
    by deliberately re-enabling this flag for just that one test module."""
    monkeypatch.setattr(settings, "csrf_protection_enabled", False)


@pytest.fixture(autouse=True)
def _disable_rate_limiting(monkeypatch):
    """Same reasoning as _disable_csrf_protection above -- webapp/rate_limit.py's in-memory
    counter is module-level state keyed by client IP, and TestClient reports a single fixed
    "testclient" IP for every request in the whole pytest process, so leaving this on would mean
    every test in the suite sharing one login/signup bucket. tests/webapp/test_rate_limiting.py
    deliberately re-enables (and resets) it to prove the real mechanism in isolation."""
    monkeypatch.setattr(settings, "rate_limiting_enabled", False)


@pytest.fixture(autouse=True)
def _set_test_encryption_key(monkeypatch):
    """Unlike csrf_protection_enabled/rate_limiting_enabled above, encryption isn't a toggle that
    can just be switched off in tests -- pmo_agents/encryption.py deliberately raises
    EncryptionKeyMissingError rather than falling back to plaintext, and every test that creates a
    Slack connector or a calendar/email/docs connection now calls into that real code path. A
    fixed, valid, test-only Fernet key (never the real .env value) makes those calls succeed
    without weakening the production default of failing loudly when unconfigured."""
    monkeypatch.setattr(settings, "encryption_key", "gVQxSTLwqSHqEqYlR4aA6ycUJqK7g7C9jZ5wq2h3-Uw=")


@pytest.fixture(autouse=True)
def _default_ai_models(monkeypatch):
    """A developer's local .env may switch the AI tiers to the simulated stand-in (no API spend).
    Tests use their own fake clients and assert the code's defaults, so they start from those
    defaults whatever the local .env says; tests about simulated mode set it themselves."""
    monkeypatch.setattr(settings, "server_ai_enabled", True)
    monkeypatch.setattr(settings, "ai_main_model", "")
    monkeypatch.setattr(settings, "ai_light_model", "")
    monkeypatch.setattr(settings, "ai_stage_models", {})
    monkeypatch.setattr(settings, "openai_reasoning_effort", "")


@pytest.fixture(autouse=True)
def _whole_product(monkeypatch):
    """The deployment pauses features for the pilot (pmo_agents/pilot_scope.py). Tests exercise the
    whole product; tests about the pilot pauses set them themselves."""
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    monkeypatch.setattr(settings, "pilot_setup", False)


@pytest.fixture(autouse=True)
def _classify_signals_one_at_a_time(monkeypatch):
    """The Work Signal Agent classifies messages concurrently in production. FakeLLMClient replays
    scripted responses in call order, which concurrency would scramble, so tests classify one at a
    time; tests/test_project_signal_agent_scripted.py re-enables concurrency with an order-free fake
    to prove the real path."""
    monkeypatch.setattr("pmo_agents.project_signal_agent.agent.CLASSIFY_CONCURRENCY", 1)


@pytest.fixture()
def pg_conn():
    """A connection to the test database, wrapped in a transaction rolled back after the test —
    no manual truncation needed between tests."""
    conn = psycopg.connect(settings.test_database_url, row_factory=dict_row, autocommit=False)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture()
def org_id(pg_conn) -> str:
    """billing_exempt=true so the shared test org never trips require_org_access's real billing-required
    redirect (webapp/auth.py) -- this fixture backs nearly every test in the suite, most of which
    have nothing to do with billing, so it represents a working, unblocked org by default rather
    than making every unrelated webapp test fixture up its own billing bypass."""
    row = pg_conn.execute(
        "INSERT INTO orgs (name, is_pilot, billing_exempt) VALUES (%s, true, true) RETURNING id", ("Test Org",)
    ).fetchone()
    return str(row["id"])


@pytest.fixture()
def member_id(pg_conn, org_id) -> str:
    """A plain member of the test org, for code that reads as a particular person (AttentionView)."""
    user_id = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('member@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    return user_id


@pytest.fixture()
def entitled_org_id(pg_conn, org_id) -> str:
    grant_entitlement(pg_conn, org_id, "intake")
    return org_id

