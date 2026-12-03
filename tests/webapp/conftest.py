import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient

from tests.fixtures.calendar_fixtures import FakeCalendarClient
from tests.fixtures.docs_export_fixtures import FakeDocsClient
from tests.fixtures.email_fixtures import FakeEmailSender
from tests.fixtures.email_sync_fixtures import FakeEmailClient
from tests.fixtures.pdf_fixtures import FakePDFRenderer
from tests.fixtures.printful_fixtures import FakePrintOnDemandClient
from tests.fixtures.slack_fixtures import FakeSlackClient
from tests.fixtures.stripe_fixtures import FakeStripeClient
from webapp import main as webapp_main
from webapp.auth import get_current_user, on_user_resolved
from webapp.deps import (
    get_db, get_email_sender, get_gmail_client, get_google_calendar_client,
    get_google_docs_client, get_microsoft_calendar_client, get_outlook_client,
    get_pdf_renderer, get_pod_client, get_slack_client, get_stripe_client, get_word_docs_client,
)
from webapp.main import app
from webapp.terms import TERMS_VERSION


class _NoCommitConnProxy:
    """Wraps the shared pg_conn fixture connection, making .commit() a no-op. The page-view
    tracking middleware (webapp/main.py::_record_page_view_safe) calls conn.commit() itself after
    every tracked view -- correct for its real, per-request pooled connection, but calling it on
    the SAME connection object pg_conn's own fixture uses would prematurely commit that fixture's
    outer, rollback-scoped transaction, permanently leaking whatever the test had written so far
    into the real pmo_agents_test database instead of rolling it back at teardown."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


@pytest.fixture()
def fake_stripe_client() -> FakeStripeClient:
    """A single shared FakeStripeClient instance per test -- exposed as its own fixture (not just
    hidden inside client/anon_client's overrides) so a test can inspect its in-memory state after
    a route call (e.g. the checkout session/subscription a route just created)."""
    return FakeStripeClient()


@pytest.fixture()
def fake_email_sender() -> FakeEmailSender:
    """Mirrors fake_stripe_client's role -- exposed separately so a test can inspect what was
    actually sent after a route call (e.g. a milestone-success notification email)."""
    return FakeEmailSender()


@pytest.fixture()
def fake_pdf_renderer() -> FakePDFRenderer:
    """Mirrors fake_stripe_client's role -- exposed separately so a test can inspect the HTML that
    actually reached the render call (Phase 48)."""
    return FakePDFRenderer()


@pytest.fixture()
def fake_slack_client() -> FakeSlackClient:
    """Mirrors fake_stripe_client's role -- exposed separately so a test can inspect what was
    built/sent/exchanged (Phase 50)."""
    return FakeSlackClient()


@pytest.fixture()
def fake_pod_client() -> FakePrintOnDemandClient:
    """Mirrors fake_stripe_client's role -- exposed separately so a test can inspect what an
    admin's "Submit to fulfillment" click actually submitted to the print-on-demand vendor."""
    return FakePrintOnDemandClient()


@pytest.fixture()
def fake_calendar_client() -> FakeCalendarClient:
    """Mirrors fake_stripe_client's role. One shared instance overrides BOTH
    get_google_calendar_client and get_microsoft_calendar_client -- the two providers implement an
    identical Protocol, so the fake doesn't need two near-duplicate scripted versions of the same
    in-memory behavior (Phase 53)."""
    return FakeCalendarClient()


@pytest.fixture()
def fake_email_client() -> FakeEmailClient:
    """Mirrors fake_calendar_client's role. One shared instance overrides BOTH get_gmail_client
    and get_outlook_client -- the two providers implement an identical EmailClient Protocol
    (Phase 54). Distinct from fake_email_sender above, which fakes the unrelated org-broadcast
    notifications.email.EmailSender Protocol."""
    return FakeEmailClient()


@pytest.fixture()
def fake_docs_client() -> FakeDocsClient:
    """Mirrors fake_calendar_client's/fake_email_client's role. One shared instance overrides
    BOTH get_google_docs_client and get_word_docs_client -- the two providers implement an
    identical DocsClient Protocol (Phase 55)."""
    return FakeDocsClient()


@pytest.fixture()
def test_user(pg_conn, org_id) -> dict:
    """A real users/user_orgs/user_consents row, scoped to the shared org_id fixture -- inserted
    directly so require_org_access's membership check (and require_terms_accepted's consent check)
    run for real against pg_conn, not mocked. The consent row is seeded here (rather than requiring
    every existing route test to accept terms itself) so this fixture keeps representing "a fully
    onboarded user" -- the terms-gate-specifically tests in test_terms.py use their own fresh user
    with no consent row instead. is_owner=true (the real per-org-roles Owner/Member split, Phase
    56) so every existing test written before roles existed -- which never accounted for a plain
    Member's own now-gated actions -- keeps passing completely unmodified; member_user below is the
    dedicated fixture for tests that specifically need a restricted, non-owner member."""
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id, email",
        ("test-user@example.com", "unused-in-tests"),
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (row["id"], org_id)
    )
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)", (row["id"], TERMS_VERSION)
    )
    return {"id": str(row["id"]), "email": row["email"]}


@pytest.fixture()
def member_user(pg_conn, org_id) -> dict:
    """A second real user, added to the same shared org_id as a plain Member (is_owner=false,
    both area-access toggles at their real default of true) -- for tests proving a non-owner
    genuinely gets 403 on Owner-gated routes, or that the Portfolio/Projects toggles are enforced
    once explicitly restricted."""
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id, email",
        ("member-user@example.com", "unused-in-tests"),
    ).fetchone()
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (row["id"], org_id))
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)", (row["id"], TERMS_VERSION)
    )
    return {"id": str(row["id"]), "email": row["email"]}


@pytest.fixture()
def client(
    pg_conn, test_user, fake_stripe_client, fake_email_sender, fake_pdf_renderer, fake_slack_client,
    fake_pod_client, fake_calendar_client, fake_email_client, fake_docs_client, monkeypatch,
):
    """Overrides get_db exactly as before, and additionally overrides get_current_user to inject
    an already-authenticated test_user -- require_org_access (which internally Depends on
    get_current_user) picks up the same override automatically since FastAPI's
    dependency_overrides key on the callable, not the call site, so no separate override of
    require_org_access is needed. Its own org-membership DB check still runs for real. Also
    overrides get_stripe_client with the shared fake (Phase 40) -- no webapp test ever calls the
    real Stripe API, the same way none ever call the real Claude API. Same for get_email_sender
    (Phase 47.4), get_pdf_renderer (Phase 48), get_slack_client (Phase 50), get_pod_client
    (merchandise), and get_google_calendar_client/get_microsoft_calendar_client (Phase 53) -- no
    webapp test ever sends a real email, generates a real PDF, or calls the real Slack/Printful/
    Google/Microsoft API. Also monkeypatches the page-view tracking middleware's own connection
    seam (main._tracking_conn) -- that middleware runs outside FastAPI's Depends() resolution
    entirely, so app.dependency_overrides can't reach it the way get_db is overridden above;
    without this, a real login/real-cookie test would have the middleware silently connect to the
    real dev database pool instead of this test's own isolated pg_conn transaction."""

    def _override_get_db():
        # Production auth now commits a new session before returning its redirect so a real
        # browser cannot race the dependency finalizer. Keep pytest's outer rollback transaction
        # intact by making those route-level commits no-ops on the shared fixture connection.
        yield _NoCommitConnProxy(pg_conn)

    def _override_get_current_user(request: Request, conn=Depends(get_db)):
        return on_user_resolved(request, conn, test_user)

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    app.dependency_overrides[get_email_sender] = lambda: fake_email_sender
    app.dependency_overrides[get_pdf_renderer] = lambda: fake_pdf_renderer
    app.dependency_overrides[get_slack_client] = lambda: fake_slack_client
    app.dependency_overrides[get_pod_client] = lambda: fake_pod_client
    app.dependency_overrides[get_google_calendar_client] = lambda: fake_calendar_client
    app.dependency_overrides[get_microsoft_calendar_client] = lambda: fake_calendar_client
    app.dependency_overrides[get_gmail_client] = lambda: fake_email_client
    app.dependency_overrides[get_outlook_client] = lambda: fake_email_client
    app.dependency_overrides[get_google_docs_client] = lambda: fake_docs_client
    app.dependency_overrides[get_word_docs_client] = lambda: fake_docs_client
    monkeypatch.setattr(webapp_main, "_tracking_conn", lambda: _NoCommitConnProxy(pg_conn))
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def member_client(pg_conn, member_user, fake_stripe_client, fake_email_sender, fake_slack_client, monkeypatch):
    """Same shape as `client`, but the injected identity is the restricted, non-owner
    `member_user` -- for tests proving a plain Member genuinely gets 403 on Owner-gated routes
    (billing, org-level Slack signal connector, membership management) or on a Portfolio/Projects
    area they've been explicitly blocked from. Only the fakes actually exercised by those routes
    are wired up here, matching operator_client's own narrower-than-`client` precedent."""

    def _override_get_db():
        yield _NoCommitConnProxy(pg_conn)

    def _override_get_current_user(request: Request, conn=Depends(get_db)):
        return on_user_resolved(request, conn, member_user)

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    app.dependency_overrides[get_email_sender] = lambda: fake_email_sender
    app.dependency_overrides[get_slack_client] = lambda: fake_slack_client
    monkeypatch.setattr(webapp_main, "_tracking_conn", lambda: _NoCommitConnProxy(pg_conn))
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def anon_client(pg_conn, fake_stripe_client, fake_email_sender, monkeypatch):
    """No auth override -- for testing the unauthenticated-redirect and real login/logout/signup/
    password-reset flows. follow_redirects=False so tests can assert on the 303 + Location header
    directly."""

    def _override_get_db():
        yield _NoCommitConnProxy(pg_conn)

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    app.dependency_overrides[get_email_sender] = lambda: fake_email_sender
    monkeypatch.setattr(webapp_main, "_tracking_conn", lambda: _NoCommitConnProxy(pg_conn))
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()
