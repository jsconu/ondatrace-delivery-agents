"""What each self-service Stripe Price unlocks.

Team ($49, up to 5 people) and PMO ($99, up to 15) are flat monthly prices, not per seat; either turns on every
core agent (the same set an operator grants with `webapp.cli provision-org`). Solo ($19) is one person with no
project cap: it turns on no agent and only lifts the free plan's project limit. Nothing here sets an AI budget:
reasoning runs on the person's own Claude. Price IDs come from settings (`stripe_price_agent_{tier}`,
`stripe_price_solo`), because test-mode and live-mode prices differ.

Old prices ($79 / $299 / $1,799, the flat prices and the per-agent prices in agent_billing_plans) still grant
access while any subscription holds them: list their IDs in `stripe_legacy_price_ids`. They leave seat limits as
they are.
"""

from __future__ import annotations

from dataclasses import dataclass

from pmo_agents.config import settings

CORE_AGENTS = frozenset({
    "intake", "backlog_ba", "status", "risk", "comms", "portfolio",
    "retrospective", "digest", "task_updates", "project_signals",
})


@dataclass(frozen=True)
class Tier:
    key: str
    name: str
    team_size: str
    seats: int  # everyone with a sign-in on the team counts, owner included (pmo_agents.billing.seats)
    monthly_usd: int


TIERS = (
    Tier("small", "Team", "Up to 5 people", 5, 49),
    Tier("medium", "PMO", "Up to 15 people", 15, 99),
)
TIERS_BY_KEY = {t.key: t for t in TIERS}

SOLO_MONTHLY_USD = 19


def solo_price_id() -> str:
    return getattr(settings, "stripe_price_solo", "") or ""


def solo_on_sale() -> bool:
    return bool(solo_price_id())


def solo_active(price_ids: set[str]) -> bool:
    """True when the Solo price is among these (and no team price decides otherwise: the caller checks that)."""
    return bool(solo_price_id()) and solo_price_id() in price_ids


def legacy_price_ids() -> set[str]:
    raw = getattr(settings, "stripe_legacy_price_ids", "") or ""
    return {p.strip() for p in raw.split(",") if p.strip()}


def next_tier(key: str) -> Tier | None:
    """The next size up that's on sale, or None from Large (beyond it is an enterprise plan)."""
    keys = [t.key for t in TIERS]
    on_sale = {t.key for t in tiers_on_sale()}
    for later in TIERS[keys.index(key) + 1:]:
        if later.key in on_sale:
            return later
    return None


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    monthly_usd: dict[str, int]  # by tier key
    description: str
    grants: frozenset[str]

    def price_id(self, tier: str) -> str:
        return getattr(settings, f"stripe_price_{self.key}_{tier}", "") or ""

    @property
    def legacy_price_id(self) -> str:
        return getattr(settings, f"stripe_price_{self.key}", "") or ""


PLANS = (
    Plan("agent", "Ondatrace AI agent", {t.key: t.monthly_usd for t in TIERS},
         "One shared memory for your whole PMO, with insights on schedules, risks and next actions.",
         CORE_AGENTS),
)
PLANS_BY_KEY = {p.key: p for p in PLANS}
BASE = PLANS_BY_KEY["agent"]


def tiers_on_sale() -> list[Tier]:
    """Tiers whose agent price is configured."""
    return [t for t in TIERS if BASE.price_id(t.key)]


def _all_price_ids(plan: Plan) -> set[str]:
    ids = {pid for pid in [plan.legacy_price_id, *(plan.price_id(t.key) for t in TIERS)] if pid}
    if plan is BASE:
        ids |= legacy_price_ids() | {getattr(settings, "stripe_price_agent_large", "") or ""}
        ids.discard("")
    return ids


def entitlements_for_prices(price_ids: set[str]) -> tuple[set[str], set[str]]:
    """(granted, managed): the entitlements these prices unlock, and every entitlement a configured
    plan controls. A managed entitlement that isn't granted is one to switch off."""
    granted: set[str] = set()
    managed: set[str] = set()
    for plan in PLANS:
        ids = _all_price_ids(plan)
        if not ids:
            continue
        managed |= plan.grants
        if ids & price_ids:
            granted |= plan.grants
    return granted, managed


def tier_for_prices(price_ids: set[str]) -> Tier | None:
    """The tier of the agent price among these, or None (no agent price, or a flat legacy one).
    If a subscription somehow holds two, the larger tier wins."""
    found = None
    for tier in TIERS:
        if BASE.price_id(tier.key) and BASE.price_id(tier.key) in price_ids:
            found = tier
    return found
