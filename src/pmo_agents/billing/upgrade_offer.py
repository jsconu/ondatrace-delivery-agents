"""The paid next step to show when a plan is what blocks something (issue #142).

One server-side answer for the web pages and the assistant's refusals, so the two never promise different things.
An offer exists only when the checkout it points to can actually sell it: Solo needs its Price configured, Team needs
a team Price. A lock is presentation only; the limits themselves are enforced where the action happens
(billing.lite_store.check_lite_write).
"""

from __future__ import annotations

from dataclasses import dataclass

from pmo_agents.billing import plans
from pmo_agents.config import settings

PROJECTS, TEAMMATES = "projects", "teammates"


@dataclass(frozen=True)
class Offer:
    plan: str            # "Solo" or "Team"
    price_usd: int
    sentence: str        # what the plan gives, one plain sentence
    trial_days: int      # 0 when this account has already had its trial
    path: str            # where an owner goes, below the organization
    is_owner: bool

    @property
    def trial_text(self) -> str:
        return (f" It starts with a {self.trial_days}-day free trial; a card is needed to start it."
                if self.trial_days else "")

    @property
    def for_owner(self) -> str:
        return f"{self.sentence}{self.trial_text}"

    @property
    def message(self) -> str:
        """What to say to this person: the offer for an owner, a pointer to the owner for anyone else."""
        return self.for_owner if self.is_owner else f"Ask your workspace owner. {self.sentence}"


def offer_for(conn, org_id: str, need: str, *, is_owner: bool = True) -> Offer | None:
    """The offer that unlocks `need` ("projects" or "teammates"), or None when nothing purchasable does or the
    account already has a subscription."""
    org = conn.execute("SELECT stripe_subscription_id, billing_exempt FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if org is None or org["billing_exempt"] or org["stripe_subscription_id"]:
        return None
    trial = settings.signup_trial_days or 0
    path = "/billing/start"
    team = plans.tiers_on_sale()
    if need == PROJECTS and plans.solo_on_sale():
        return Offer("Solo", plans.SOLO_MONTHLY_USD,
                     f"Solo is ${plans.SOLO_MONTHLY_USD} a month for one person, with as many projects as you need.",
                     trial, path, is_owner)
    if need in (PROJECTS, TEAMMATES) and team:
        t = team[0]
        gives = ("as many projects as you need" if need == PROJECTS else "one shared project record")
        return Offer("Team", t.monthly_usd,
                     f"Team is ${t.monthly_usd} a month for up to {t.seats} people, with {gives}.",
                     trial, path, is_owner)
    return None
