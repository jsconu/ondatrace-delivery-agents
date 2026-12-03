"""Help Bot -- an in-app conversational assistant for logged-in webapp users asking how to USE
Ondatrace' own features (navigation, what a page shows, what a toggle does). Explicitly not a
customer-facing bot and not a PM-advice bot -- the product's own specialist agents already give
project-management guidance about a user's real projects.

Unlike every other conversational agent in this codebase, this one has no side effects beyond its
own transcript, so it needs no tool-use loop at all: one non-looping LLM call per turn (tools=[]).
No @require_entitlement -- confirmed design (Phase 35): available to any logged-in, terms-accepted
user regardless of their org's purchased capabilities, since this is product-usage support
infrastructure, not a purchasable PM capability like the other 12 agents.
"""

from __future__ import annotations

import re
from pathlib import Path

from pmo_agents.help_agent import session as session_mod
from pmo_agents.llm_client import LLMClient
from pmo_agents.llm_router import default_client

MAX_TRANSCRIPT_MESSAGES = 20  # trims what's SENT to the model each turn; the FULL transcript is
                              # always persisted -- unlike Intake's conversation (which naturally
                              # ends at charter finalization), a help conversation has no natural
                              # end, so this bounds token growth on a long-lived session.

_README_PATH = Path(__file__).parent.parent.parent.parent / "README.md"


def _load_web_ui_doc() -> str:
    """Reads README.md fresh on every call (cheap -- a small local file) and extracts the "## Web
    UI" section verbatim, up to the next "## " heading -- the single source of truth for what this
    product's pages actually do, never a separately hand-maintained copy that could drift."""
    text = _README_PATH.read_text(encoding="utf-8")
    match = re.search(r"^## Web UI\n(.*?)(?=^## )", text, re.DOTALL | re.MULTILINE)
    return match.group(1).strip() if match else ""


def _build_system_prompt() -> str:
    return f"""You are the in-app help assistant for Ondatrace. You help logged-in users \
understand HOW TO USE this product's own features -- navigation, what a page shows, what a toggle \
or button does. You do NOT give project-management advice about a user's own real projects (the \
Ondatrace's project and attention workflows already do that) -- if asked something like that, say so plainly \
and point them to the relevant page instead.

Here is the product's own current feature documentation -- your ONLY source of truth for what this \
app does. Never invent a page, button, or behavior not described here:

{_load_web_ui_doc()}

Ground rules:
1. Ground every answer in the documentation above -- if something isn't covered, say so honestly \
rather than guessing.
2. Be concise and specific -- name the actual page/link, not a vague description.
3. Respond with plain text only; there are no tools to call."""


def _recent_messages(transcript: list[dict], max_messages: int) -> list[dict]:
    """Slices to the last max_messages entries, then drops from the front until the window starts
    with a user-role message -- the Messages API requires the first message to be role="user";
    since the transcript strictly alternates user/assistant, a naive slice can otherwise start on
    an assistant turn depending on the total transcript length's parity."""
    window = transcript[-max_messages:]
    while window and window[0].get("role") != "user":
        window = window[1:]
    return window


def run_help_turn(conn, user_id: str, message: str, llm_client: LLMClient | None = None) -> dict:
    llm_client = llm_client or default_client()
    session = session_mod.load_or_create(conn, user_id)
    session.transcript.append({"role": "user", "content": message})

    system_prompt = _build_system_prompt()
    recent = _recent_messages(session.transcript, MAX_TRANSCRIPT_MESSAGES)
    result = llm_client.send(system=system_prompt, messages=recent, tools=[])
    session.transcript.append({"role": "assistant", "content": result.raw_content})

    session_mod.persist(conn, session)
    return {"assistant_message": result.text, "transcript": session.transcript}
