"""What the pilot leaves out, in one place.

For the design-partner pilot Ondatrace offers one loop: connect work, review findings on Today, decide,
act and follow through (docs/implementation/pilot-scope.md). The features below are paused for it.
Pausing is more than hiding a link: a paused feature's pages answer with a plain "paused" page
(webapp/main.py checks every request against PATHS), its scheduled jobs don't run, it makes no model
calls, and nothing it produces reaches Today. Its code and data stay, so bringing one back is taking
it out of PILOT_PAUSED_FEATURES.

Voice has had its own switch (VOICE_ENABLED) since before the pilot and keeps it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pmo_agents.config import settings

_ORG = r"/orgs/[^/]+"
_PROJECT = _ORG + r"/projects/[^/]+"


@dataclass(frozen=True)
class Feature:
    label: str
    # Full-path regular expressions for the feature's pages and actions; empty for background-only work.
    paths: tuple[str, ...] = ()
    # Only these methods are paused (None: all), e.g. schedule edits while the schedule stays readable.
    methods: frozenset[str] | None = None


FEATURES: dict[str, Feature] = {
    "coaching": Feature("Coaching", (_ORG + r"/coaching(/.*)?",)),
    "industry_watch": Feature("Industry watch", (_ORG + r"/industry(/.*)?",)),
    "intake": Feature("Project intake conversations", (_ORG + r"/intake(/.*)?",)),
    "backlog": Feature("Backlog management", (_PROJECT + r"/backlog(/.*)?",)),
    "schedule_editing": Feature("Schedule editing", (_PROJECT + r"/schedule(/.*)?",), frozenset({"POST"})),
    "resources": Feature("Resource and budget tracking", (_PROJECT + r"/resources(/.*)?",)),
    "metrics": Feature("Custom metrics", (_PROJECT + r"/metrics(/.*)?",)),
    # Status and portfolio report generation; Today and the project pages stay.
    "reports": Feature("Status and portfolio reports", (
        _PROJECT + r"/reports(/.*)?", _PROJECT + r"/generate-update", _ORG + r"/portfolio/reports(/.*)?")),
    "exports": Feature("Document and PDF exports", (r"/orgs/.*/export\.(pdf|txt)", r"/orgs/.*/export-doc/[^/]+")),
    # Recurring status communications. Drafts tied to a finding (a worsened status, a new serious
    # risk) stay: they are targeted help, reviewed before anything is sent.
    "comms_cadence": Feature("Scheduled status communications"),
    "digests": Feature("Recurring digests"),
    "mcp": Feature("Using Ondatrace through an AI assistant", (r"/account/assistants(/.*)?", r"/mcp/approve/.*")),
    "purchasing": Feature("Self-service purchasing", (
        _ORG + r"/billing/(choose-agents|manage-agents|checkout-success|checkout-cancel|portal)",)),
    # Reading Gmail needs Google's paid security assessment, which the pilot can't fund. The Google
    # sign-in stops asking for Gmail (workspace_accounts.py); Calendar and Docs stay.
    "gmail": Feature("Gmail", (r"/email/connect/google", r"/oauth/email/google/callback",
                               r"/account/connections/google/mail")),
    # Google (Calendar, Meet, Docs) and Zoom need each provider's approval before people outside our
    # own accounts can connect (docs/app_review.md). Until then, connecting them is switched off;
    # connections made earlier keep syncing.
    "google_zoom": Feature("Connecting Google or Zoom", (
        r"/account/connect/google", r"/oauth/account/google/callback",
        r"/calendar/connect/google", r"/oauth/calendar/google/callback",
        r"/docs/connect/google", r"/oauth/docs/google/callback",
        _ORG + r"/meetings/connect/(zoom|google_meet)", r"/oauth/meetings/(zoom|google_meet)/callback")),
    # Connecting tools from inside Ondatrace. Decided 2026-11-14: people connect their tools in their own Claude,
    # which reads them and sends what they choose to Ondatrace. The connect steps pause, and since 2026-11-16 so
    # does the whole Sources page (owner: nobody has anything connected there, so it no longer matters).
    "direct_connectors": Feature("Connecting tools inside Ondatrace", (
        r"/account/connect/[^/]+", r"/(calendar|docs|email)/connect/(google|microsoft)",
        _ORG + r"/connectors/slack/connect-signal", _ORG + r"/meetings/connect-microsoft", _ORG + r"/meetings/connect/[^/]+",
        _PROJECT + r"/connectors/(jira|slack)/connect",
        _ORG + r"/sources(/.*)?")),
    # The text adventure (Zork-style) and Banana Duel (gorillas). Kept for later, off in production.
    "easter_eggs": Feature("Games", (_ORG + r"/(adventure|gorillas)(/.*)?",)),
}

_COMPILED = {name: tuple(re.compile(p) for p in f.paths) for name, f in FEATURES.items()}


def paused(name: str) -> bool:
    if name not in FEATURES:
        raise KeyError(f"Unknown pilot feature {name!r}")
    return name in (settings.pilot_paused_features or ())


def paused_for_request(path: str, method: str) -> Feature | None:
    """The paused feature a request belongs to, if any."""
    name = paused_name_for_request(path, method)
    return FEATURES[name] if name else None


def feature_name_for_request(path: str, method: str) -> str | None:
    """Resolve a feature independently of its pilot switch or a team's subscription."""
    for name, patterns in _COMPILED.items():
        feature = FEATURES[name]
        if ((feature.methods is None or method in feature.methods)
                and any(p.fullmatch(path) for p in patterns)):
            return name
    return None


def paused_name_for_request(path: str, method: str) -> str | None:
    # A path can belong to more than one feature (Google sign-in is under "gmail", "google_zoom" and
    # "direct_connectors"), so any paused feature that covers it pauses it.
    for name, patterns in _COMPILED.items():
        feature = FEATURES[name]
        if (paused(name) and (feature.methods is None or method in feature.methods)
                and any(p.fullmatch(path) for p in patterns)):
            return name
    return None


# Paid add-ons always require their own explicit entitlement, independently of pilot switches.
# The same rule applies to pages, Today items and scheduled jobs.
ADDONS = frozenset({"coaching", "industry_watch"})


def org_has_addon(conn, org_id, name: str) -> bool:
    if name not in ADDONS:
        return False
    row = conn.execute(
        "SELECT 1 FROM org_entitlements WHERE org_id = %s AND agent_name = %s AND enabled",
        (str(org_id), name),
    ).fetchone()
    return row is not None


def available(name: str, conn=None, org_id=None) -> bool:
    """Paid add-ons fail closed without an entitlement; other features follow the pilot switch."""
    if name in ADDONS:
        return conn is not None and org_id is not None and org_has_addon(conn, org_id, name)
    return not paused(name)


def addon_sql(alias: str, name: str) -> str:
    """SQL predicate: the row's organization (alias.org_id) has the add-on."""
    if name not in ADDONS:
        raise KeyError(name)
    return (f"EXISTS (SELECT 1 FROM org_entitlements addon_e WHERE addon_e.org_id = {alias}.org_id "
            f"AND addon_e.agent_name = '{name}' AND addon_e.enabled)")

