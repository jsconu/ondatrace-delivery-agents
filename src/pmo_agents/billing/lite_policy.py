"""Proposed Ondatrace Lite policy primitives.

These are pure policy checks for future route/MCP integration, NOT an activation
path. A caller must load authoritative org plan state and atomically enforce
limits in its database transaction; never infer Lite from billing_exempt.
"""
from dataclasses import dataclass
from enum import Enum


class AccountPlan(str, Enum):
    LITE = "free_individual"
    SOLO = "solo"  # $19 a month: Lite with no project cap
    TEAM = "team"


class LiteCapability(str, Enum):
    READ_PROJECT = "read_project"
    PRIVATE_EVIDENCE = "submit_private_evidence"
    INVITE_MEMBER = "invite_member"
    CREATE_PROJECT = "create_project"
    BACKGROUND_MONITORING = "background_monitoring"
    SHARED_EVIDENCE = "share_evidence"
    SOURCE_WRITEBACK = "source_writeback"


@dataclass(frozen=True)
class LiteLimits:
    max_members: int = 1
    max_active_projects: int = 1
    max_private_evidence_per_month: int = 100
    retention_days: int = 30


DEFAULT_LITE_LIMITS = LiteLimits()
# Solo differs from the free plan in the project cap only: everything else stays as Lite.
SOLO_LIMITS = LiteLimits(max_active_projects=1_000_000)


def limits_for(plan: "AccountPlan | None") -> LiteLimits:
    return SOLO_LIMITS if plan == AccountPlan.SOLO else DEFAULT_LITE_LIMITS


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str = ""
    upgrade_required: bool = False


def evaluate_lite_action(
    capability: LiteCapability,
    *,
    active_projects: int = 0,
    members: int = 1,
    private_evidence_this_month: int = 0,
    limits: LiteLimits = DEFAULT_LITE_LIMITS,
) -> PolicyDecision:
    """Fail closed for unsupported operations and exhausted Lite quotas.

    Counts must be current, authoritative and checked atomically with writes.
    This helper does not perform database access, allocation or authentication.
    """
    if min(active_projects, members, private_evidence_this_month) < 0:
        return PolicyDecision(False, "Invalid account usage state")
    if capability == LiteCapability.READ_PROJECT:
        return PolicyDecision(True)
    if capability == LiteCapability.PRIVATE_EVIDENCE:
        if private_evidence_this_month >= limits.max_private_evidence_per_month:
            return PolicyDecision(False, "Lite's monthly private-evidence limit has been reached.", True)
        return PolicyDecision(True)
    if capability == LiteCapability.CREATE_PROJECT:
        if active_projects >= limits.max_active_projects:
            return PolicyDecision(False, "Lite includes one active project. Upgrade for more.", True)
        return PolicyDecision(True)
    if capability == LiteCapability.INVITE_MEMBER:
        if members >= limits.max_members:
            return PolicyDecision(False, "Lite supports one person. Upgrade to invite a team.", True)
        return PolicyDecision(True)
    return PolicyDecision(False, "This capability requires Ondatrace Team.", True)
