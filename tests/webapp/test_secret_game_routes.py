"""Tests for the hidden text-adventure route (webapp/routes/secret_game.py). Since the room-map
variant is randomly picked server-side (secret_game.engine.new_game_state), these drive the game
by reading back which variant the server actually chose from the DB, rather than mocking
random.choice -- testing through the real route end to end regardless of which variant lands.
"""

from markupsafe import escape

from pmo_agents.secret_game.engine import describe_room

_WINNING_COMMANDS = {
    "archive": ["north", "east", "take brass key", "west", "north", "take trophy"],
    "backlog_warehouse": ["north", "east", "take warehouse key", "west", "west", "take compass"],
    "sandbox_vault": ["east", "take admin badge", "north", "take golden citation"],
}

_FIRST_MOVE = {"archive": "north", "backlog_warehouse": "north", "sandbox_vault": "east"}


def _current_variant(pg_conn, user_id):
    return pg_conn.execute(
        "SELECT state->>'variant' AS variant FROM secret_game_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["variant"]


def _current_state(pg_conn, user_id):
    return pg_conn.execute(
        "SELECT state FROM secret_game_sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["state"]


def _play_to_win(client, org_id, pg_conn, user_id):
    client.get(f"/orgs/{org_id}/adventure")
    if _current_state(pg_conn, user_id).get("won"):
        # Force the server-side reset-on-next-command before reading the (now fresh) variant.
        client.post(f"/orgs/{org_id}/adventure", data={"command": "look"})

    variant = _current_variant(pg_conn, user_id)
    resp = None
    for command in _WINNING_COMMANDS[variant]:
        resp = client.post(f"/orgs/{org_id}/adventure", data={"command": command})
    return resp


def test_get_creates_a_session_with_a_real_variant(client, pg_conn, org_id, test_user):
    resp = client.get(f"/orgs/{org_id}/adventure")
    assert resp.status_code == 200
    assert _current_variant(pg_conn, test_user["id"]) in _WINNING_COMMANDS


def test_winning_the_hidden_adventure_has_no_points_or_badges(client, pg_conn, org_id, test_user):
    resp = _play_to_win(client, org_id, pg_conn, test_user["id"])
    assert resp.status_code == 200
    assert "YOU HAVE WON" in resp.text

    points = pg_conn.execute(
        "SELECT count(*) AS c FROM point_events WHERE user_id = %s AND event_type = 'secret_game_won'",
        (test_user["id"],),
    ).fetchone()["c"]
    badges = pg_conn.execute(
        "SELECT count(*) AS c FROM user_badges WHERE user_id = %s AND badge_key = 'secret_seeker'",
        (test_user["id"],),
    ).fetchone()["c"]
    assert points == 0
    assert badges == 0

def test_winning_sets_pending_confetti_but_a_reload_of_the_win_screen_does_not(
    client, pg_conn, org_id, test_user,
):
    """This route has no redirect to hang a query param on -- the win screen sets
    window.PMO_PENDING_CONFETTI directly in its own inline script (base.html's shared script
    picks it up). It should fire exactly once, on the turn the win actually happens -- not again
    on a plain page reload of the (already-won) screen.

    Note: base.html's OWN shared script unconditionally references window.PMO_PENDING_CONFETTI
    (its `if (window.PMO_PENDING_CONFETTI) ...` read) on every page, so the bare substring is
    never a valid signal here -- only the conditional ASSIGNMENT line, present solely inside
    secret_game.html's own {% if just_won %} guard, actually distinguishes the two cases."""
    assignment = 'window.PMO_PENDING_CONFETTI = "You escaped!"'
    resp = _play_to_win(client, org_id, pg_conn, test_user["id"])
    assert assignment in resp.text

    resp = client.get(f"/orgs/{org_id}/adventure")
    assert "YOU HAVE WON" in resp.text
    assert assignment not in resp.text


def test_reload_after_winning_still_shows_the_win_screen(client, pg_conn, org_id, test_user):
    _play_to_win(client, org_id, pg_conn, test_user["id"])
    resp = client.get(f"/orgs/{org_id}/adventure")
    assert "YOU HAVE WON" in resp.text


def test_replaying_after_a_win_gets_a_fresh_playthrough_without_rewards(client, pg_conn, org_id, test_user):
    _play_to_win(client, org_id, pg_conn, test_user["id"])
    variant_after_first_win = _current_variant(pg_conn, test_user["id"])

    resp = _play_to_win(client, org_id, pg_conn, test_user["id"])
    assert "YOU HAVE WON" in resp.text
    # A genuine second playthrough's win is still a real completion -- confetti fires again even
    # though the point award itself is (correctly) not repeated. Checks the actual conditional
    # assignment, not the bare "PMO_PENDING_CONFETTI" substring -- base.html's own shared script
    # references that name unconditionally on every page, so only the assignment line is meaningful.
    assert 'window.PMO_PENDING_CONFETTI = "You escaped!"' in resp.text

    count = pg_conn.execute(
        "SELECT count(*) AS c FROM point_events WHERE user_id = %s AND event_type = 'secret_game_won'",
        (test_user["id"],),
    ).fetchone()["c"]
    assert count == 0
    # Not asserting the variant differs -- random.choice can legitimately re-pick the same one --
    # only that a genuine reset-and-replay cycle completed without a second point award.
    assert variant_after_first_win in _WINNING_COMMANDS


def test_unrecognized_command_gives_a_plain_response(client, org_id):
    client.get(f"/orgs/{org_id}/adventure")
    resp = client.post(f"/orgs/{org_id}/adventure", data={"command": "dance"})
    assert resp.status_code == 200
    assert "not sure" in resp.text.lower()


def test_moving_to_a_new_room_does_not_duplicate_its_description(client, pg_conn, org_id, test_user):
    """A successful move's OWN transcript response already IS the new room's description --
    confirmed live as a real bug: it was rendered a second time right after, in a trailing line."""
    client.get(f"/orgs/{org_id}/adventure")
    variant = _current_variant(pg_conn, test_user["id"])
    resp = client.post(f"/orgs/{org_id}/adventure", data={"command": _FIRST_MOVE[variant]})

    room_text = describe_room(_current_state(pg_conn, test_user["id"]))
    assert resp.text.count(str(escape(room_text))) == 1


def test_a_response_that_is_not_the_room_description_still_shows_it_once(client, pg_conn, org_id, test_user):
    """'help' doesn't describe the room -- the trailing context line should still appear, and
    exactly once, so a player doesn't lose track of where they are after a non-room response."""
    client.get(f"/orgs/{org_id}/adventure")
    resp = client.post(f"/orgs/{org_id}/adventure", data={"command": "help"})

    room_text = describe_room(_current_state(pg_conn, test_user["id"]))
    assert resp.text.count(str(escape(room_text))) == 1
