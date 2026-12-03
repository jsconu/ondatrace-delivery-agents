"""Short, in-voice lines shown on server-rendered pages, picked per page state, to make routine
project-tracking work feel a little less like drudgery (see the feedback-pmo-agents-delightful-ux
memory: sprinkle small delightful moments throughout the app, not just the marketing site). Picked
server-side via random.choice since these are plain Jinja pages, not the mascot's own client-side
click interaction in base.html's inline script -- consistent with this app's near-zero-JS
convention everywhere except that one deliberate exception.
"""

from __future__ import annotations

import random

TASK_UPDATES_PENDING_QUOTES = [
    "Found {n} thing{s} worth a second look. Your call.",
    "{n} update{s} waiting on your okay.",
    "I did the reading. You do the deciding.",
    "{n} suggestion{s} sitting here, no rush.",
]

TASK_UPDATES_CAUGHT_UP_QUOTES = [
    "Nothing waiting on you right now. Nice work staying on top of it.",
    "All clear here. Go do something more interesting.",
    "Caught up. Will let you know if that changes.",
]

TASK_UPDATES_EMPTY_QUOTES = [
    "No updates yet. Once a scan runs, anything worth your attention shows up here.",
    "Quiet so far. Watching for real evidence, not guessing.",
]


def task_updates_quote(pending_count: int, has_history: bool) -> str:
    """pending_count > 0 always wins (there's something real to act on); otherwise a caught-up
    line if history exists at all, else an honest "nothing's run yet" line -- mirrors this
    codebase's own "never guess, say what's actually true" instinct, just in a lighter voice."""
    if pending_count > 0:
        template = random.choice(TASK_UPDATES_PENDING_QUOTES)
        return template.format(n=pending_count, s="" if pending_count == 1 else "s")
    if has_history:
        return random.choice(TASK_UPDATES_CAUGHT_UP_QUOTES)
    return random.choice(TASK_UPDATES_EMPTY_QUOTES)


STATUS_ON_TRACK_QUOTES = [
    "Everything checks out. No surprises to report.",
    "On track, for real reasons, not vibes.",
    "Green across the board. I checked.",
]

STATUS_AT_RISK_QUOTES = [
    "A few things worth watching. Nothing urgent yet.",
    "Worth watching, not worth panicking.",
    "Flagging this early so it does not become a fire drill.",
]

STATUS_OFF_TRACK_QUOTES = [
    "This one needs attention. Here is exactly why.",
    "Not great news, but at least it is specific.",
    "Off track, and I can show my work.",
]

STATUS_INSUFFICIENT_DATA_QUOTES = [
    "Not enough recent activity to say for sure. Better than guessing.",
    "Too quiet to call it either way. Log something and I will take another look.",
]

STATUS_NOT_SCANNED_QUOTES = [
    "Have not looked yet. Run a scan and I will tell you the truth.",
    "No opinion yet. Ask me again after a scan.",
]


def status_quote(overall_status: str | None) -> str:
    """overall_status is Status Agent's own classification (or None if this project has never
    been scanned) -- the quote always agrees with that real classification, never a separately
    "nicer" spin on it, matching the rubric's own off_track/at_risk/insufficient_data ordering."""
    if overall_status == "on_track":
        return random.choice(STATUS_ON_TRACK_QUOTES)
    if overall_status == "at_risk":
        return random.choice(STATUS_AT_RISK_QUOTES)
    if overall_status == "off_track":
        return random.choice(STATUS_OFF_TRACK_QUOTES)
    if overall_status == "insufficient_data":
        return random.choice(STATUS_INSUFFICIENT_DATA_QUOTES)
    return random.choice(STATUS_NOT_SCANNED_QUOTES)
