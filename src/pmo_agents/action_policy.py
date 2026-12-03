"""Central policy for turning an agent proposal into an allowed system action.

Agents may propose actions. This module decides whether the application may execute them
automatically or must place them behind human review. It is intentionally deterministic and
contains no LLM confidence input.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ActionKind(str, Enum):
    RECORD_EVIDENCE = "record_evidence"
    TASK_UPDATE = "task_update"
    VERIFIED_STATE_CHANGE = "verified_state_change"
    COMMITTED_MILESTONE_CHANGE = "committed_milestone_change"
    INTERNAL_COMMUNICATION = "internal_communication"
    EXTERNAL_COMMUNICATION = "external_communication"
    CLOSE_RISK = "close_risk"
    CLOSE_ISSUE = "close_issue"
    EXTERNAL_RECORD_CHANGE = "external_record_change"


class ActionDisposition(str, Enum):
    AUTO_EXECUTE = "auto_execute"
    REQUIRE_REVIEW = "require_review"
    FORBIDDEN = "forbidden"


@dataclass(frozen=True)
class ActionPolicyDecision:
    disposition: ActionDisposition
    reason: str

    @property
    def may_execute(self) -> bool:
        return self.disposition == ActionDisposition.AUTO_EXECUTE


def decide_action(
    action: ActionKind,
    *,
    operating_mode: str = "autonomous",
    customer_facing: bool = False,
    has_resolution_evidence: bool = False,
) -> ActionPolicyDecision:
    """Return the deterministic execution policy for a proposed action.

    This starts by centralizing rules that already exist across Ondatrace and adds one conservative
    guardrail: a customer-facing task is review-only even in autonomous mode. Higher-consequence
    actions stay review-only until a later feature explicitly adds a narrower, tested policy.

    The resolution-evidence argument exists now so risk/issue closure can migrate away from
    detector-disappearance semantics without inventing a second policy API later. Closure remains
    human-reviewed for the moment.
    """
    if action == ActionKind.RECORD_EVIDENCE:
        return ActionPolicyDecision(
            ActionDisposition.AUTO_EXECUTE,
            "Recording source evidence does not change a project commitment.",
        )

    if action == ActionKind.TASK_UPDATE:
        if customer_facing:
            return ActionPolicyDecision(
                ActionDisposition.REQUIRE_REVIEW,
                "Customer-facing work requires human review before an agent changes task state.",
            )
        if operating_mode == "autonomous":
            return ActionPolicyDecision(
                ActionDisposition.AUTO_EXECUTE,
                "Autonomous mode permits bounded native-task field updates.",
            )
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "Coaching mode keeps task changes behind human review.",
        )

    if action == ActionKind.COMMITTED_MILESTONE_CHANGE:
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "A committed milestone is a stakeholder commitment and always requires human review.",
        )

    if action == ActionKind.VERIFIED_STATE_CHANGE:
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "External evidence may propose changes to verified project state but cannot apply them directly.",
        )

    if action == ActionKind.EXTERNAL_COMMUNICATION:
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "External communication can create stakeholder commitments and requires human review.",
        )

    if action == ActionKind.INTERNAL_COMMUNICATION:
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "Internal agent-written communication remains review-first until a narrower send policy is enabled.",
        )

    if action == ActionKind.EXTERNAL_RECORD_CHANGE:
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "Changing a record in a customer's own tool always needs a person's approval (write_back.py).",
        )

    if action in (ActionKind.CLOSE_RISK, ActionKind.CLOSE_ISSUE):
        suffix = (
            " Resolution evidence is present."
            if has_resolution_evidence
            else " No resolution evidence was supplied."
        )
        return ActionPolicyDecision(
            ActionDisposition.REQUIRE_REVIEW,
            "Closing management attention is review-first; detector absence alone is insufficient." + suffix,
        )

    return ActionPolicyDecision(
        ActionDisposition.FORBIDDEN,
        "No execution policy exists for this action.",
    )
