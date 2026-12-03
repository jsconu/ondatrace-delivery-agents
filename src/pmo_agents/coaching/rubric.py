"""What coaching rates a senior project, program or delivery leader on, and what each score means.

Six categories, each scored 1-5 only when the reviewed text gives evidence for it. Presence is judged
from words alone (directness, calm, acknowledging bad news): coaching never sees video, so it never
comments on body language, and it never guesses how anyone felt.
"""

from __future__ import annotations

CATEGORIES: dict[str, dict[str, str]] = {
    "decisions": {
        "name": "Decisions and follow-through",
        "looks_like": "Every decision ends with an owner, a date, and who else needs to know. Commitments get checked on.",
    },
    "clarity": {
        "name": "Clear, concise communication",
        "looks_like": "Leads with the point or the ask. Short, plain words. No hedging that hides a risk.",
    },
    "alignment": {
        "name": "Keeping stakeholders aligned",
        "looks_like": "Carries decisions to every team they affect. Names who needs to know and makes sure they hear.",
    },
    "risk": {
        "name": "Raising risks early",
        "looks_like": "Probes vague reassurance ('a bit tight'), turns it into dates and impact, and escalates with options.",
    },
    "listening": {
        "name": "Listening and running the room",
        "looks_like": "Asks open questions, lets people finish, keeps talk time balanced and the meeting on its purpose.",
    },
    "presence": {
        "name": "Presence and tone",
        "looks_like": "Calm and direct without being dismissive. Acknowledges bad news. Few fillers or apologies.",
    },
}

SCORE_LABELS = {1: "Needs focus", 2: "Developing", 3: "Solid", 4: "Strong", 5: "Role model"}

SOURCE_TYPES = ("meeting", "email", "chat")


def category_name(category: str) -> str:
    return CATEGORIES.get(category, {}).get("name", category)
