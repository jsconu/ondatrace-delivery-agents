"""Pure, deterministic text-adventure engine -- no LLM, no live randomness inside a turn, same
"deterministic before narrative" bias as every rubric elsewhere in this app. A command produces a
new session state plus a plain-text response; the caller (webapp/routes/secret_game.py) persists
the state and renders the response. The only randomness anywhere in this module is picking WHICH
room-map variant a fresh playthrough uses (new_game_state) -- once picked, everything within that
playthrough is deterministic.
"""

from __future__ import annotations

import random

from pmo_agents.secret_game.rooms import ROOM_MAPS

_DIRECTION_ALIASES = {
    "n": "north", "north": "north", "s": "south", "south": "south",
    "e": "east", "east": "east", "w": "west", "west": "west",
}

HELP_TEXT = "Try: look, go <direction> (or just north/south/east/west/n/s/e/w), take <item>, inventory (or i), help."


def new_game_state() -> dict:
    """Picks a fresh, random room-map variant -- called both for a brand-new player and to
    re-randomize a replay after a previous win (see session.py::load_or_create)."""
    variant = random.choice(list(ROOM_MAPS))
    return {
        "variant": variant,
        "current_room": ROOM_MAPS[variant]["start_room"],
        "inventory": [], "taken_items": [], "unlocked_exits": [], "won": False,
    }


def _map_for(state: dict) -> dict:
    return ROOM_MAPS[state["variant"]]


def _room(state: dict, room_key: str) -> dict:
    return _map_for(state)["rooms"][room_key]


def describe_room(state: dict) -> str:
    room = _room(state, state["current_room"])
    lines = [room["description"]]
    visible_items = [item for item in room["items"] if item not in state["taken_items"]]
    if visible_items:
        lines.append("You see: " + ", ".join(visible_items) + ".")
    return "\n".join(lines)


def apply_command(state: dict, raw_command: str) -> tuple[dict, str]:
    """Returns (new_state, response_text). Never raises -- an unrecognized command is just a
    plain-text "you're not sure how" response, same tolerant style as every text-input surface
    elsewhere in this app (Help/Intake chat)."""
    if state.get("won"):
        return state, (
            "You've already claimed the treasure this time around. Come back another time for a "
            "fresh adventure."
        )

    command = raw_command.strip().lower()
    if not command:
        return state, "Try a command -- type 'help' if you're stuck."
    if command in ("help", "?"):
        return state, HELP_TEXT
    if command in ("look", "l"):
        return state, describe_room(state)
    if command in ("inventory", "i", "inv"):
        if not state["inventory"]:
            return state, "You aren't carrying anything."
        return state, "You are carrying: " + ", ".join(state["inventory"]) + "."

    words = command.split()
    verb = words[0]
    argument = " ".join(words[1:]) if len(words) > 1 else None

    if verb in _DIRECTION_ALIASES:
        return _move(state, _DIRECTION_ALIASES[verb])
    if verb == "go" and argument in _DIRECTION_ALIASES:
        return _move(state, _DIRECTION_ALIASES[argument])
    if verb in ("take", "get", "grab") and argument:
        return _take(state, argument)
    if verb == "drop" and argument:
        return _drop(state, argument)

    return state, "You're not sure how to do that. Type 'help' for a list of commands."


def _move(state: dict, direction: str) -> tuple[dict, str]:
    room = _room(state, state["current_room"])
    exit_def = room["exits"].get(direction)
    if exit_def is None:
        return state, f"There's no way {direction} from here."

    if not isinstance(exit_def, dict):
        new_state = {**state, "current_room": exit_def}
        return new_state, describe_room(new_state)

    target = exit_def["target"]
    required = exit_def.get("requires_item")
    exit_key = f"{state['current_room']}->{target}"
    already_unlocked = exit_key in state["unlocked_exits"]

    if required and not already_unlocked:
        if required not in state["inventory"]:
            return state, exit_def["locked_message"]
        new_state = {
            **state, "current_room": target,
            "unlocked_exits": state["unlocked_exits"] + [exit_key],
        }
        return new_state, f"The {required} fits! The door creaks open.\n\n" + describe_room(new_state)

    new_state = {**state, "current_room": target}
    return new_state, describe_room(new_state)


def _resolve_item(query: str, candidates: list[str]) -> str | None:
    """A player naturally abbreviates a multi-word item name ("key" for "brass key") -- an exact
    match against `candidates` wins outright; otherwise, a query that's a substring of exactly ONE
    candidate resolves to it. Two or more candidates matching the same shorthand (not a case this
    game's own room maps ever produce today, but a real future risk once a room could hold two
    "key"-like items) deliberately returns None rather than silently guessing which one -- same
    fail-closed instinct as the rest of this codebase, just applied to a text-parser edge case."""
    if query in candidates:
        return query
    matches = [c for c in candidates if query in c]
    return matches[0] if len(matches) == 1 else None


def _take(state: dict, item: str) -> tuple[dict, str]:
    room = _room(state, state["current_room"])
    visible_items = [i for i in room["items"] if i not in state["taken_items"]]
    resolved = _resolve_item(item, visible_items)
    if resolved is None:
        return state, f"There's no {item} here to take."

    new_state = {
        **state,
        "inventory": state["inventory"] + [resolved],
        "taken_items": state["taken_items"] + [resolved],
    }
    game_map = _map_for(state)
    if resolved == game_map["winning_item"]:
        new_state["won"] = True
        return new_state, game_map["winning_text"]
    return new_state, f"You take the {resolved}."


def _drop(state: dict, item: str) -> tuple[dict, str]:
    resolved = _resolve_item(item, state["inventory"])
    if resolved is None:
        return state, f"You aren't carrying a {item}."
    new_state = {**state, "inventory": [i for i in state["inventory"] if i != resolved]}
    return new_state, f"You drop the {resolved}."
