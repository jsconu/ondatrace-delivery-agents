"""Charter data model: the structured output of an Intake conversation.

`validate_for_finalization` is the single source of truth for doc 01's acceptance criterion
"no null required fields except those explicitly marked unconfirmed" — a required field may be
empty only if the agent has explicitly acknowledged the gap (confidence="unconfirmed"); a field
that's simply never been asked about blocks finalization.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Confidence = Literal["confirmed", "inferred", "unconfirmed"]
InfluenceLevel = Literal["high", "medium", "low"]


class FieldValue(BaseModel):
    value: str | None = None
    confidence: Confidence | None = None  # None = not yet asked at all

    def is_resolved(self) -> bool:
        return bool(self.value) or self.confidence == "unconfirmed"


class ListItem(BaseModel):
    text: str
    confidence: Confidence = "confirmed"


class Milestone(BaseModel):
    name: str | None = None
    target_date: str | None = None
    owner: str | None = None
    status: str | None = None
    date_confidence: Confidence | None = None


class Stakeholder(BaseModel):
    name: str | None = None
    role: str | None = None
    org: str | None = None
    contact_info: dict = Field(default_factory=dict)
    is_customer_contact: bool = False
    influence_level: InfluenceLevel | None = None


class OpenQuestion(BaseModel):
    field: str
    reason: str


class CharterState(BaseModel):
    project_name: FieldValue = Field(default_factory=FieldValue)
    sponsor: FieldValue = Field(default_factory=FieldValue)
    problem_statement: FieldValue = Field(default_factory=FieldValue)

    objectives: list[ListItem] = Field(default_factory=list)
    success_criteria: list[ListItem] = Field(default_factory=list)
    scope_in: list[ListItem] = Field(default_factory=list)
    scope_out: list[ListItem] = Field(default_factory=list)

    target_completion_date: FieldValue = Field(default_factory=FieldValue)
    milestones: list[Milestone] = Field(default_factory=list)

    budget_estimate: FieldValue = Field(default_factory=FieldValue)
    budget_owner: FieldValue = Field(default_factory=FieldValue)

    constraints: list[ListItem] = Field(default_factory=list)
    assumptions: list[ListItem] = Field(default_factory=list)
    known_risks: list[ListItem] = Field(default_factory=list)

    stakeholders: list[Stakeholder] = Field(default_factory=list)


# Required fields per doc 01 / the default question tree. Kept in code (not derived from the
# question tree JSON) since "required" here means "blocks finalization," a stricter concept than
# the question tree's own per-question required flag used for conversational pacing.
REQUIRED_SCALAR_FIELDS = ("project_name", "sponsor", "problem_statement")
REQUIRED_LIST_FIELDS = ("objectives", "success_criteria", "scope_in")


def validate_for_finalization(state: CharterState) -> list[OpenQuestion]:
    open_questions: list[OpenQuestion] = []

    for field_name in REQUIRED_SCALAR_FIELDS:
        field_value: FieldValue = getattr(state, field_name)
        if not field_value.is_resolved():
            open_questions.append(
                OpenQuestion(field=field_name, reason="required field has no confirmed value")
            )

    for field_name in REQUIRED_LIST_FIELDS:
        items: list[ListItem] = getattr(state, field_name)
        if not items:
            open_questions.append(
                OpenQuestion(field=field_name, reason="required list field is empty")
            )

    return open_questions


def to_markdown(state: CharterState, project_name_fallback: str = "Untitled Project") -> str:
    def scalar(fv: FieldValue) -> str:
        if fv.value:
            suffix = " *(inferred, not directly confirmed)*" if fv.confidence == "inferred" else ""
            return f"{fv.value}{suffix}"
        return "_unconfirmed_"

    def bullet_list(items: list[ListItem]) -> str:
        if not items:
            return "_none recorded_"
        lines = []
        for item in items:
            if item.confidence == "unconfirmed":
                suffix = " *(unconfirmed)*"
            elif item.confidence == "inferred":
                suffix = " *(inferred, not directly confirmed)*"
            else:
                suffix = ""
            lines.append(f"- {item.text}{suffix}")
        return "\n".join(lines)

    title = state.project_name.value or project_name_fallback

    milestone_lines = (
        "\n".join(
            f"- **{m.name or 'Unnamed milestone'}** — "
            f"{m.target_date or '_unconfirmed date_'} (owner: {m.owner or '_unassigned_'})"
            for m in state.milestones
        )
        or "_none recorded_"
    )

    stakeholder_lines = (
        "\n".join(
            f"- {s.name or 'Unnamed'} — {s.role or 'role unspecified'} ({s.org or 'org unspecified'})"
            for s in state.stakeholders
        )
        or "_none recorded_"
    )

    return f"""# Project Charter: {title}

**Sponsor:** {scalar(state.sponsor)}

## Problem Statement
{scalar(state.problem_statement)}

## Objectives
{bullet_list(state.objectives)}

## Success Criteria
{bullet_list(state.success_criteria)}

## Scope In
{bullet_list(state.scope_in)}

## Scope Out
{bullet_list(state.scope_out)}

## Timeline
- Target completion/launch: {scalar(state.target_completion_date)}

## Milestones
{milestone_lines}

## Budget
- Estimate: {scalar(state.budget_estimate)}
- Owner: {scalar(state.budget_owner)}

## Constraints
{bullet_list(state.constraints)}

## Assumptions
{bullet_list(state.assumptions)}

## Known Risks
{bullet_list(state.known_risks)}

## Stakeholders
{stakeholder_lines}
"""
