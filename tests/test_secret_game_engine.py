from pmo_agents.secret_game.engine import HELP_TEXT, apply_command, describe_room, new_game_state
from pmo_agents.secret_game.rooms import ROOM_MAPS


def _state(variant="archive", **overrides):
    base = {
        "variant": variant,
        "current_room": ROOM_MAPS[variant]["start_room"],
        "inventory": [], "taken_items": [], "unlocked_exits": [], "won": False,
    }
    base.update(overrides)
    return base


def test_new_game_state_picks_a_real_variant():
    state = new_game_state()
    assert state["variant"] in ROOM_MAPS
    assert state["current_room"] == ROOM_MAPS[state["variant"]]["start_room"]
    assert state["inventory"] == []
    assert state["won"] is False


def test_every_room_map_is_internally_consistent():
    """Structural integrity across all 3 variants -- every exit points to a real room, the
    winning item actually exists somewhere in that variant, start_room is a real room."""
    for variant, game_map in ROOM_MAPS.items():
        rooms = game_map["rooms"]
        assert game_map["start_room"] in rooms, variant
        all_items = {item for room in rooms.values() for item in room["items"]}
        assert game_map["winning_item"] in all_items, variant
        for room_key, room in rooms.items():
            for direction, exit_def in room["exits"].items():
                target = exit_def["target"] if isinstance(exit_def, dict) else exit_def
                assert target in rooms, f"{variant}/{room_key}/{direction} -> missing room {target}"


def test_look_help_and_inventory():
    state = _state()
    _, text = apply_command(state, "look")
    assert text == describe_room(state)
    _, text = apply_command(state, "help")
    assert text == HELP_TEXT
    _, text = apply_command(state, "inventory")
    assert "aren't carrying" in text


def test_movement_blocked_without_key_then_succeeds_with_it():
    state = _state(current_room="hallway")
    new_state, text = apply_command(state, "north")
    assert new_state["current_room"] == "hallway"
    assert "locked" in text.lower()

    state_with_key = _state(current_room="hallway", inventory=["brass key"])
    new_state, text = apply_command(state_with_key, "north")
    assert new_state["current_room"] == "archive"
    assert "fits" in text.lower()


def test_take_item_adds_to_inventory_and_removes_from_room():
    state = _state(current_room="break_room")
    new_state, text = apply_command(state, "take brass key")
    assert "brass key" in new_state["inventory"]
    assert "brass key" in new_state["taken_items"]
    assert "you take" in text.lower()

    _, text2 = apply_command(new_state, "take brass key")
    assert "there's no" in text2.lower()


def test_taking_the_winning_item_wins():
    state = _state(current_room="archive")
    new_state, text = apply_command(state, "take trophy")
    assert new_state["won"] is True
    assert "YOU HAVE WON" in text


def test_apply_command_on_an_already_won_state_is_a_safe_no_op():
    state = _state(won=True)
    new_state, text = apply_command(state, "look")
    assert new_state == state
    assert "already claimed" in text.lower()


def test_drop_item():
    state = _state(inventory=["brass key"])
    new_state, text = apply_command(state, "drop brass key")
    assert new_state["inventory"] == []
    assert "drop" in text.lower()


def test_take_and_drop_accept_a_shorthand_that_unambiguously_matches_one_item():
    """A player naturally abbreviates "brass key" to "key" -- confirmed as a real UX gap live."""
    state = _state(current_room="break_room")
    new_state, text = apply_command(state, "take key")
    assert "brass key" in new_state["inventory"]
    assert "you take the brass key" in text.lower()

    _, drop_text = apply_command(new_state, "drop key")
    assert "brass key" in drop_text.lower()


def test_take_shorthand_still_fails_closed_when_nothing_matches():
    state = _state(current_room="break_room")
    _, text = apply_command(state, "take widget")
    assert "there's no widget" in text.lower()


def test_unrecognized_command():
    _, text = apply_command(_state(), "dance")
    assert "not sure" in text.lower()


def test_go_direction_form_matches_bare_direction():
    state = _state()
    a, _ = apply_command(state, "north")
    b, _ = apply_command(state, "go north")
    assert a == b
