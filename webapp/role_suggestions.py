"""Role-tailored copy for the Today page's new-org prompt and the Getting Started intro (Phase
52) -- a small, hand-authored constant, mirroring webapp/billing_bundles.py::STARTER_BUNDLES's own
precedent rather than a new table/agent. Deliberately scoped to these two touchpoints only; a
broader personalization pass is a natural future extension, not built here.
"""

from __future__ import annotations

ROLE_SUGGESTIONS = {
    "ceo_founder": {
        "headline": "See the whole portfolio at a glance",
        "blurb": "Start one project, then check the Portfolio dashboard for a rolled-up, cited view across everything.",
    },
    "svp_vp": {
        "headline": "See the whole portfolio at a glance",
        "blurb": "Start one project, then check the Portfolio dashboard for a rolled-up, cited view across everything.",
    },
    "portfolio_manager": {
        "headline": "Get a couple of projects scanned first",
        "blurb": "Start a project or two through a conversation, then use the Portfolio dashboard for a cross-project view of what needs attention.",
    },
    "project_manager": {
        "headline": "Start your first project",
        "blurb": "A short chat builds a real charter, then Schedule and Task Updates keep it moving day to day.",
    },
    "team_member": {
        "headline": "Your PM will likely set this up",
        "blurb": "Once a project exists here, you'll see your tasks and updates on this page.",
    },
}

DEFAULT_SUGGESTION = {
    "headline": "Start your first project",
    "blurb": "New here — kick things off with a conversation, not a blank form.",
}


def suggestion_for_role(role_category: str | None) -> dict:
    return ROLE_SUGGESTIONS.get(role_category, DEFAULT_SUGGESTION)
