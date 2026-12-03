"""Starter bundles (Phase 49) -- a small, hand-authored constant. The 10-agent set is small and
static, so a DB-driven tier table would be over-engineering for this; a bundle is purely a
signup-time "quick pick" convenience, not a real pricing tier (there's no discount, no separate
Stripe Price -- picking a bundle just pre-checks its agents, still billed individually a la carte).
Signup-time only: manage_agents.html (an existing customer adjusting their subscription) never
reads this -- bundles are a first-decision aid, not something an existing customer needs.
"""

from __future__ import annotations

STARTER_BUNDLES = {
    "solo_pm": {
        "label": "Solo PM",
        "agents": {"intake", "status", "risk"},
        "blurb": "Just you, keeping a handful of projects honest.",
    },
    "first_pmo": {
        "label": "Standing up a first PMO",
        "agents": {"intake", "status", "risk", "comms", "backlog_ba"},
        "blurb": "A small team formalizing how it tracks and communicates work.",
    },
    "full_portfolio": {
        "label": "Full portfolio oversight",
        "agents": {"intake", "backlog_ba", "status", "risk", "comms", "portfolio", "task_updates"},
        "blurb": "Multiple projects, one place to see what needs attention.",
    },
}
