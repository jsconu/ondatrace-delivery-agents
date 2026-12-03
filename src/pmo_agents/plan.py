"""What an organization may see and do on its plan: the one place that knows.

Callers (page gate, menu, templates, assistant tools) ask `plan_for(conn, org_id)` and then `plan.allows(...)`,
`plan.may_call(...)` or `plan.is_free`. Nobody else reads `org_account_plans`, tests a plan's name, or keeps a
list of hidden pages or allowed tools. A free (Lite) account is one person with one project whose own Claude does
the reading and reviewing (owner decisions 2026-11-14 and 2026-11-15), so it has no team, portfolio, connector or
sending features. Team and pilot organizations keep everything.

Deployment switches (`pilot_scope`: coaching, games, direct connectors...) are a separate layer: a page is open
only when both say yes. What a plan must pay or activate next is the billing gate's business, not this module's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pmo_agents.billing.lite_policy import AccountPlan, LiteLimits, limits_for
from pmo_agents.billing.lite_store import account_plan

_ORG = r"/orgs/[^/]+"
_PROJECT = _ORG + r"/projects/[^/]+"

# Capability name -> the pages and actions behind it (full-path patterns). A free account has none of them.
CAPABILITY_PAGES: dict[str, tuple[str, ...]] = {
    "team_admin": (_ORG + r"/members(/.*)?",),
    "portfolio": (_ORG + r"/(portfolio|portfolio-summary|status-draft)(/.*)?",),
    "shared_memory": (_ORG + r"/(decisions|long-term-memory|memory)(/.*)?",),
    "usage": (_ORG + r"/usage",),
    "automation": (_ORG + r"/automation(/.*)?",),
    "activity": (_ORG + r"/(activity|notifications)(/.*)?",),
    "meetings": (_ORG + r"/meetings(/.*)?",),
    # Reading tools is the person's own Claude's job. The Sources page itself stays: for a free account it shows
    # the "Set up in Claude" steps, so only what hangs below it is closed.
    "connectors": (_ORG + r"/(discovery|connectors)(/.*)?", _ORG + r"/sources/.+", _PROJECT + r"/confirm-discovery(/.*)?"),
    "personal_tools": (_ORG + r"/(calendar|email|docs)(/.*)?",),
    "project_import": (_ORG + r"/projects/import(/.*)?",),
    "project_groups": (_ORG + r"/projects/groups(/.*)?", _PROJECT + r"/groups(/.*)?"),
    "project_people": (_PROJECT + r"/people(/.*)?",),
    # Sending moves to the person's own Claude (decided 2026-11-15).
    "sending": (_ORG + r"/attention/finding/[^/]+/(send-message|schedule-meeting)",),
}
_COMPILED = tuple((name, tuple(re.compile(p) for p in patterns)) for name, patterns in CAPABILITY_PAGES.items())
FREE_DENIED = frozenset(CAPABILITY_PAGES)

# Assistant writes a free account's Claude may make: its own evidence, reviews, suggestions and support requests.
# Both suggest-only; nothing here approves or changes a project (owner decisions 2026-11-14 and 2026-11-15).
FREE_ASSISTANT_WRITES = frozenset({
    "submit_host_evidence", "delete_host_evidence", "submit_portfolio_findings", "rate_item",
    "schedule_review", "propose_change", "create_support_case", "add_support_case_detail", "create_project",
})
FREE_REFUSAL = ("That is part of Ondatrace Team. On the free plan your Claude can set up your project, save updates, review it, "
                "file findings and rate them.")


# Pages a free account is sent elsewhere instead of refused: there is no Sources page when people connect their tools
# in their own Claude, so its address leads to the welcome page, where the Claude steps are.
_FREE_MOVED = ((re.compile(_ORG + r"/sources/?"), "/welcome"),)


def capability_for(path: str) -> str | None:
    """The capability a page or action belongs to, or None when it belongs to none."""
    for name, patterns in _COMPILED:
        if any(p.fullmatch(path) for p in patterns):
            return name
    return None


@dataclass(frozen=True)
class Plan:
    """An organization's plan as callers need it. `kind` is None for pilot, exempt and legacy organizations."""

    kind: AccountPlan | None = None

    @property
    def is_free(self) -> bool:
        """One person on their own Claude, no team features: the free plan and Solo ($19) both."""
        return self.kind in (AccountPlan.LITE, AccountPlan.SOLO)

    @property
    def is_solo(self) -> bool:
        return self.kind == AccountPlan.SOLO

    @property
    def limits(self) -> LiteLimits | None:
        """The one-person plan's limits (Solo has no project cap), or None when the plan has none."""
        return limits_for(self.kind) if self.is_free else None

    def allows(self, capability: str) -> bool:
        if capability not in CAPABILITY_PAGES:
            raise KeyError(f"Unknown capability {capability!r}")
        return not (self.is_free and capability in FREE_DENIED)

    def page_open(self, path: str) -> bool:
        """Whether this plan may open a page or send an action to this path."""
        capability = capability_for(path)
        return capability is None or self.allows(capability)

    def moved_to(self, path: str) -> str | None:
        """Where a free plan is sent instead of this page, as a path below its organization, or None."""
        if self.is_free:
            for pattern, target in _FREE_MOVED:
                if pattern.fullmatch(path):
                    return "/orgs/" + path.split("/")[2] + target
        return None

    def may_call(self, tool: str) -> bool:
        """Whether this plan's assistant may call a tool that writes. Reads are not decided here."""
        return not self.is_free or tool in FREE_ASSISTANT_WRITES

    def refusal(self, tool: str) -> str:
        return FREE_REFUSAL


def plan_for(conn, org_id) -> Plan:
    """The one lookup. Read it once per request or call and pass the Plan around."""
    return Plan(account_plan(conn, str(org_id)))


def user_is_free_only(conn, user_id) -> bool:
    """True when the person belongs to organizations and every one of them is on the free plan."""
    rows = conn.execute("SELECT org_id FROM user_orgs WHERE user_id = %s", (str(user_id),)).fetchall()
    return bool(rows) and all(plan_for(conn, r["org_id"]).is_free for r in rows)


def first_org_of(conn, user_id) -> str | None:
    row = conn.execute("SELECT org_id FROM user_orgs WHERE user_id = %s ORDER BY created_at LIMIT 1",
                       (str(user_id),)).fetchone()
    return str(row["org_id"]) if row else None
