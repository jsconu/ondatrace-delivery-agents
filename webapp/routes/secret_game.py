"""The hidden text-adventure easter egg. Reached only by typing a randomly-rotating magic word
somewhere on any page (no visible link anywhere in the app points here) -- see
webapp/templating.py::_inject_secret_trigger for the word rotation and base.html's shared inline
script for the client-side keystroke buffer that redirects here once it matches.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request

from pmo_agents.secret_game.engine import apply_command, describe_room
from pmo_agents.secret_game.session import load_or_create, persist, reset_for_new_playthrough
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _trailing_room_text(session, computed_room_text: str) -> str | None:
    """The terminal already renders each transcript turn's own response verbatim -- and a
    successful move (or 'look') already returns describe_room() as that response. Showing the
    same room description a second time right after would duplicate it. Only surface this
    trailing line when the most recent turn's response doesn't already cover it -- including the
    very first visit, before there's a turn to check at all."""
    if session.transcript and session.transcript[-1]["response"] == computed_room_text:
        return None
    return computed_room_text


@router.get("/orgs/{org_id}/adventure")
def secret_game_view(
    org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db),
):
    session = load_or_create(conn, user["id"])
    room_text = describe_room(session.state)
    return templates.TemplateResponse(
        request, "secret_game.html",
        {"org_id": org_id, "session": session, "room_text": _trailing_room_text(session, room_text)},
    )


@router.post("/orgs/{org_id}/adventure")
def secret_game_command_view(
    org_id: str, request: Request, command: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    session = load_or_create(conn, user["id"])
    was_won_before = session.state.get("won")
    if was_won_before:
        # A player who already won and comes back to type another command gets a freshly
        # re-randomized playthrough -- a plain page reload (the GET route) never resets, only
        # trying to act again does, so the win screen itself survives a refresh intact.
        reset_for_new_playthrough(session)
        was_won_before = False

    new_state, response_text = apply_command(session.state, command)
    session.state = new_state
    session.transcript = session.transcript + [{"command": command, "response": response_text}]
    persist(conn, session)

    just_won = bool(new_state.get("won")) and not was_won_before
    # The hidden adventure is intentionally disconnected from points/levels. It stays a pure
    # easter egg: fun to discover, but not part of the product's reward or progression model.

    room_text = describe_room(session.state)
    return templates.TemplateResponse(
        request, "secret_game.html",
        {
            "org_id": org_id, "session": session, "room_text": _trailing_room_text(session, room_text),
            "just_won": just_won,
        },
    )
