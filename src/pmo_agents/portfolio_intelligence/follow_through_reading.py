"""What a decision follow-through observation means to a project manager, in one place.

decision_diffusion.observe_impacts records facts: where it looked (a tool's reading of the task, a source-backed project
date, a connected plan, a customer commitment, a dependent task), the approved and observed values, which tool the
reading came from, and whether that tool is still being read. read() turns one fact into the headline, the reason the
card shows and the next step. Nothing here touches the database, so every wording is tested with plain values.

Rules that hold for every kind:
- dates are said the way a person says them ("November 14"), never as stored ("2026-11-14");
- a reading from a tool that has stopped updating supports no conclusion: it says when it was last read and asks for
  nothing to change until the tool is checked;
- a reason says what the evidence shows; the next step says what to do, and only when there is something specific.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

SOURCE = "source"                       # a connected tool's reading of the approved task
CLAIM = "claim"                         # a source-backed project date (an email, a proposal)
CONNECTED_PLAN = "connected_plan"       # a project linked to the decision's project; nothing compared yet
CUSTOMER_COMMITMENT = "customer_commitment"   # the work a customer promise waits on is now due after the promise
DEPENDENT_TASK = "dependent_task"       # the work a dependent task waits on is now due after that task

_FIELD_WORDS = {"due_date": "date", "target_completion_date": "date", "planned_start_date": "start date"}


@dataclass(frozen=True)
class Fact:
    kind: str
    observation: str                    # matches | divergent | unknown | needs_review
    label: str                          # what was looked at: "PLAT-412 · SSO token service", "Portal 2.0"
    field: str                          # the approved change's field, e.g. due_date
    expected: object                    # the approved value
    observed: object = None             # what the place shows (for a commitment: the promised date)
    source_name: str | None = None      # "Jira", "an email"
    last_read: object = None            # when the tool behind the reading was last read successfully
    stale: bool = False                 # that tool is not being read now (failing, signed out, paused, off ...)
    origin: str | None = None           # the decision's project, for a connected plan
    path: tuple[str, ...] = ()          # project names linking origin to the connected plan
    dependent_task: str | None = None   # the task now due before the work it waits on


@dataclass(frozen=True)
class Reading:
    headline: str
    reason: str
    next_step: str


def plain(value, today: date | None = None) -> str:
    """A value as a person would say it: "November 14" for a date (with the year when it isn't this year)."""
    if value is None or value == "":
        return "nothing"
    day = value.date() if isinstance(value, datetime) else value if isinstance(value, date) else None
    if day is None:
        try:
            day = date.fromisoformat(str(value)[:10])
        except ValueError:
            return str(value).replace("_", " ")
    year = "" if day.year == (today or date.today()).year else f", {day.year}"
    return f"{day:%B} {day.day}{year}"


def field_words(field: str) -> str:
    return _FIELD_WORDS.get(field, field.replace("_", " "))


def read(fact: Fact) -> Reading:
    """The headline, reason and next step for one observation."""
    return {SOURCE: _source, CLAIM: _claim, CONNECTED_PLAN: _connected_plan,
            CUSTOMER_COMMITMENT: _customer_commitment, DEPENDENT_TASK: _dependent_task}[fact.kind](fact)


def _source(f: Fact) -> Reading:
    field, label, name, expected = field_words(f.field), f.label, f.source_name or "The source", plain(f.expected)
    if f.stale:
        when = plain(f.last_read)
        seen = {"matches": f"{name} last showed the approved {field} for {label}, on {when}.",
                "divergent": f"The approved {field} is {expected}. {name} last showed {plain(f.observed)} for {label}, on {when}.",
                "unknown": f"The approved {field} is {expected}. {name} had no {field} for {label} when it was last read, on {when}."}
        return Reading(f"Can't check {label}: {name} is out of date",
                       seen[f.observation] + f" {name} has not been read since then, so the current {field} is unknown.",
                       f"Ask the person responsible for {label} to check the current {field} in {name} before updating the plan.")
    if f.observation == "matches":
        return Reading(f"The {field} already matches for {label}",
                       f"{name} already shows the approved {field}, {expected}, for {label}. "
                       "Nothing here shows whether the work itself is done.",
                       f"Keep the {field}. If you need to confirm the work is finished, ask the person responsible for {label}.")
    if f.observation == "divergent":
        return Reading(f"Which {field} should the team use for {label}?",
                       f"The approved {field} is {expected}. {name} still shows {plain(f.observed)} for {label}.",
                       f"Ask the person responsible for {label} to confirm which {field} to use.")
    return Reading(f"Check the missing {field}: {label}",
                   f"The approved {field} is {expected}. {name} has no {field} for {label} yet.",
                   f"Refresh {name} or ask its owner before deciding whether a change is needed.")


def _claim(f: Fact) -> Reading:
    field, label, where, expected = field_words(f.field), f.label, f.source_name or "a source", plain(f.expected)
    if f.observation == "matches":
        return Reading(f"The {field} already matches for {label}",
                       f"The approved {field} is {expected}, and {where} says the same. "
                       "Nothing here shows whether the plan itself followed.",
                       f"Keep the {field}. If you need to confirm the work is finished, ask the person responsible for {label}.")
    return Reading(f"Which {field} should the team use for {label}?",
                   f"The approved {field} is {expected}. {where[:1].upper() + where[1:]} still says {plain(f.observed)}.",
                   "Check with whoever sent it which date is current before changing anything.")


def _connected_plan(f: Fact) -> Reading:
    field, label = field_words(f.field), f.label
    link = " → ".join(f.path) if f.path else label
    return Reading(f"Review the affected plan: {label}",
                   f"{f.origin or 'A connected project'} has an approved {field} change, now {plain(f.expected)}. "
                   f"Confirmed connections link {link}. The connection alone does not prove {label}'s plan needs changing.",
                   f"Check {label}'s plan with its owner against the new {field}.")


def _customer_commitment(f: Fact) -> Reading:
    label = f.label
    return Reading(f"Customer promise at risk: {label}",
                   f"The work {label} waits on is now due {plain(f.expected)}. That is after {label}'s customer "
                   f"commitment of {plain(f.observed)}.",
                   "Agree with the owners whether to change the commitment or the plan before the customer hears it "
                   "another way.")


def _dependent_task(f: Fact) -> Reading:
    label, task = f.label, f.dependent_task or "a dependent task"
    return Reading(f"Dependent task now due first: {label}",
                   f"The work {label} waits on is now due {plain(f.expected)}. That is after the dependent task {task}, "
                   f"which is due {plain(f.observed)}.",
                   "Review that date or the dependency with its owner before changing either.")
