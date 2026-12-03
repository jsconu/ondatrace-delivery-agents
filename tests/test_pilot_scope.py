"""Features paused for the pilot are off at every layer: pages, links, jobs, model calls and Today.
No database needed."""

import re

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from pmo_agents import pilot_scope
from pmo_agents.config import settings


@pytest.fixture()
def pilot(monkeypatch):
    """The deployment default: everything in PILOT_PAUSED_FEATURES paused."""
    default = type(settings).model_fields["pilot_paused_features"].default
    monkeypatch.setattr(settings, "pilot_paused_features", list(default))


def test_the_default_pauses_known_features_only():
    default = type(settings).model_fields["pilot_paused_features"].default
    # Self-service purchasing is open: pilots check out with a pilot promotion code. It stays a
    # feature that can be paused again through PILOT_PAUSED_FEATURES.
    # Assistants ("mcp") are the product now (2026-11-15), so they are on by default too.
    assert set(default) == set(pilot_scope.FEATURES) - {"purchasing", "mcp"}
    with pytest.raises(KeyError):
        pilot_scope.paused("coachin")


def test_paused_pages_are_matched_and_the_core_loop_is_not(pilot):
    paused = lambda path, method="GET": pilot_scope.paused_for_request(path, method)  # noqa: E731
    for path in ["/orgs/o/coaching", "/orgs/o/coaching/r1", "/orgs/o/industry/run", "/orgs/o/intake/new",
                 "/orgs/o/projects/p/backlog", "/orgs/o/projects/p/resources/budget", "/orgs/o/projects/p/metrics",
                 "/orgs/o/projects/p/reports", "/orgs/o/projects/p/generate-update", "/orgs/o/portfolio/reports",
                 "/orgs/o/portfolio/export.pdf", "/orgs/o/projects/p/export-doc/c1",
                 "/email/connect/google", "/account/connections/google/mail",
                 "/account/connect/google", "/calendar/connect/google", "/docs/connect/google",
                 "/orgs/o/meetings/connect/zoom", "/orgs/o/meetings/connect/google_meet",
                 "/orgs/o/adventure", "/orgs/o/gorillas"]:
        assert paused(path), path
    # The schedule stays readable; only edits pause.
    assert paused("/orgs/o/projects/p/schedule") is None
    assert paused("/orgs/o/projects/p/schedule/tasks", "POST")
    for path in ["/orgs/o/today", "/orgs/o/projects", "/orgs/o/projects/p", "/orgs/o/portfolio",
                 "/orgs/o/decisions", "/orgs/o/drafts/d1", "/orgs/o/meetings",
                 "/orgs/o/billing/setup", "/orgs/o/billing/choose-agents",
                 "/orgs/o/projects/p/task-updates", "/orgs/o/long-term-memory",
                 # Managing and disconnecting tools connected earlier stays available.
                 "/orgs/o/connectors/c1/disconnect", "/oauth/slack/callback"]:
        assert paused(path) is None, path


def test_connecting_tools_inside_ondatrace_pauses_every_connect_step(pilot):
    """Tools connect in the person's own Claude (2026-11-14); every connect step in Ondatrace pauses, even
    one that also belongs to a feature that is switched back on."""
    for path in ["/email/connect/microsoft", "/account/connect/microsoft", "/calendar/connect/microsoft",
                 "/docs/connect/microsoft", "/orgs/o/meetings/connect/webex", "/orgs/o/meetings/connect-microsoft",
                 "/orgs/o/connectors/slack/connect-signal", "/orgs/o/projects/p/connectors/jira/connect",
                 "/orgs/o/sources/jira/connect", "/orgs/o/sources/salesforce/oauth", "/orgs/o/sources/teams/oauth",
                 "/orgs/o/sources/smartsheet/connect", "/orgs/o/sources/kantata/connect"]:
        assert pilot_scope.paused_name_for_request(path, "GET") == "direct_connectors", path
    assert pilot_scope.paused_name_for_request("/orgs/o/sources/jira/connect", "POST") == "direct_connectors"
    for path in ["/orgs/o/sources", "/orgs/o/sources/slack", "/orgs/o/sources/jira/s1/import"]:   # the whole page
        assert pilot_scope.paused_name_for_request(path, "GET") == "direct_connectors", path
    settings.pilot_paused_features = ["direct_connectors"]   # Gmail itself back on: its connect step still pauses
    assert pilot_scope.paused_name_for_request("/email/connect/google", "GET") == "direct_connectors"
    settings.pilot_paused_features = []
    assert pilot_scope.paused_name_for_request("/email/connect/microsoft", "GET") is None


def test_every_paused_pattern_matches_a_real_route():
    """A pattern with a typo would quietly pause nothing."""
    import importlib
    import pkgutil

    import webapp.routes
    routers = [importlib.import_module(f"webapp.routes.{info.name}").router
               for info in pkgutil.iter_modules(webapp.routes.__path__)]
    paths = [route.path for router in routers for route in router.routes]
    # A provider placeholder stands for "google", which is the one paused (Gmail).
    samples = {re.sub(r"\{[^}]+\}", "x1", path.replace("{provider}", provider))
               for path in paths for provider in ("google", "zoom")}
    for name, feature in pilot_scope.FEATURES.items():
        for pattern in feature.paths:
            assert any(re.fullmatch(pattern, s) for s in samples), (name, pattern)


def test_a_paused_page_answers_with_a_plain_page_before_any_route_runs(pilot):
    from webapp.main import app
    client = TestClient(app, follow_redirects=False)
    page = client.get("/orgs/abc/coaching", headers={"accept": "text/html"})
    assert page.status_code == 404 and "Coaching isn't available for this team" in page.text
    assert 'href="/orgs/abc/today"' in page.text
    action = client.post("/orgs/abc/industry/run")
    assert action.status_code == 404 and action.json()["error"] == "Industry watch isn't available for this team."


def test_paused_jobs_never_run(pilot, monkeypatch):
    from pmo_agents.worker.jobs import build_catalog
    names = {spec.name for spec in build_catalog()}
    assert not any(n.startswith("digest_") for n in names)
    assert {"portfolio_reasoning", "signal_scan", "meeting_process", "project_cycle"} <= names
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    names = {spec.name for spec in build_catalog()}
    assert "industry_watch" in names and "digest_weekly" in names


def test_paused_add_on_jobs_run_only_for_teams_that_bought_it(pilot, monkeypatch):
    from pmo_agents import pilot_scope
    from pmo_agents.worker import jobs
    from pmo_agents.worker.runner import Scope
    monkeypatch.setattr(jobs, "_industry_watch_scopes", lambda conn: [Scope("a", "a"), Scope("b", "b")])
    monkeypatch.setattr(pilot_scope, "org_has_addon", lambda conn, org_id, name: org_id == "b")
    spec = next(s for s in jobs.build_catalog() if s.name == "industry_watch")
    assert [s.org_id for s in spec.list_scopes(None)] == ["b"]


def test_today_gets_no_coaching_or_industry_guidance(pilot, monkeypatch):
    from pmo_agents import guidance
    monkeypatch.setattr(guidance, "tips_for_items", lambda *a: pytest.fail("coaching tips while paused"))

    class NoBrief:
        def needs_action(self):
            pytest.fail("industry prompts while paused")

    items = [{"kind": "finding", "headline": "x"}]
    assert guidance.annotate(None, "o", "u", items, brief=NoBrief()) == []
    assert "people_side" in items[0]   # change management stays


def test_industry_suggestions_leave_today_while_paused(pilot, monkeypatch):
    from pmo_agents.portfolio_intelligence.item_kinds import proposal_still_observed
    assert "industry_impact" in proposal_still_observed("scp")
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    assert "industry_impact" in proposal_still_observed("scp")


def test_google_sign_in_stops_asking_for_gmail(pilot, monkeypatch):
    from pmo_agents import workspace_accounts as wa
    google = wa.offered("google")
    assert "gmail" not in google.scopes and "calendar.events" in google.scopes and "drive.file" in google.scopes
    assert [kind for kind, _ in google.services] == ["calendar", "docs"]
    assert "Mail.Read" in wa.offered("microsoft").scopes   # Outlook is unaffected
    monkeypatch.setattr(settings, "google_client_id", "id")
    assert "gmail" not in wa.WorkspaceAccounts().build_authorize_url("google", "s", "https://x/cb")
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    assert "gmail.readonly" in wa.offered("google").scopes


def test_menu_leaves_out_paused_destinations(pilot):
    from webapp.templating import templates
    html = templates.get_template("base.html").render(
        nav_org_id="o1", org_id=None, user={"email": "a@b.c"}, nav_membership=None, org_membership=None,
        nav_org_count=1, request=Request({"type": "http", "path": "/orgs/o1/today", "query_string": b"", "headers": []}))
    assert "/orgs/o1/coaching" not in html and "/orgs/o1/industry" not in html
    assert "/account/assistants" not in html and "/orgs/o1/today" in html


def test_games_leave_no_trace_while_paused(pilot):
    from webapp.templating import _inject_secret_trigger
    assert _inject_secret_trigger(None) == {"secret_trigger_word": ""}


def test_every_connector_type_belongs_to_one_pilot_source():
    """A new connector type must be declared on a pilot source (pilot_setup.SOURCES[...].reads) or
    named as not one; otherwise pilots would silently never read it."""
    from pmo_agents import jira_import, pilot_setup
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
    stored = set(CONNECTOR_FACTORIES) | {jira_import.SITE_TYPE, jira_import.PROJECT_TYPE} | {
        pilot_setup.personal_type(p, k) for p in ("google", "microsoft") for k in ("email", "calendar")}
    declared = [t for s in pilot_setup.SOURCES.values() for t in s.reads]
    assert len(declared) == len(set(declared)), "a type is declared on two sources"
    assert stored - pilot_setup.NOT_A_SOURCE <= set(declared)


def test_every_connect_path_guards_a_real_route():
    """Pilot connect gating is by path; a renamed route must fail here rather than silently escape."""
    import itertools
    import re
    from fastapi.routing import APIRoute
    from pmo_agents import pilot_setup
    from webapp.main import app

    def routes(items):
        for r in items:
            inner = getattr(r, "router", None) or getattr(r, "original_router", None)
            if inner is not None and not isinstance(r, APIRoute):
                yield from routes(inner.routes)
            elif isinstance(r, APIRoute):
                yield re.compile(re.sub(r"\\{[^}]+\\}", "[^/]+", re.escape(r.path)))

    def samples(pattern):
        """Concrete paths a connect pattern stands for: each alternative, optional parts in and out."""
        pattern = pattern.replace("[^/]+", "x")
        parts = re.split(r"(\([^()]*\)\??)", pattern)
        choices = []
        for part in parts:
            m = re.fullmatch(r"\(([^()]*)\)(\?)?", part)
            choices.append(m.group(1).split("|") + ([""] if m.group(2) else []) if m else [part])
        return ["".join(c) for c in itertools.product(*choices)]

    templates = list(routes(app.routes))
    for key, source in pilot_setup.SOURCES.items():
        for pattern in source.connect_paths:
            for path in samples(pattern):
                assert any(t.fullmatch(path) for t in templates), f"{key}: {path} (from {pattern}) matches no route"
