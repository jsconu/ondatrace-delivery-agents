"""Room maps for the hidden text-adventure easter egg. Three genuinely different variants -- not
just re-skinned text on one shared graph -- so replaying (session.py resets to a fresh, randomly
picked variant every time a user who has already won triggers it again) actually feels different:
"sandbox_vault" is a short 3-room chain, "archive" is a 4-room chain with one locked spur, and
"backlog_warehouse" is a 5-room hub with two separate branches (the key and the locked final room
are both direct siblings off the hub, rather than one behind the other).

Each room: {"name", "description", "items": [item_key, ...], "exits": {direction: target_room |
{"target", "requires_item", "locked_message"}}}. engine.py is the only thing that reads this shape.
"""

from __future__ import annotations

ROOM_MAPS: dict[str, dict] = {
    "archive": {
        "start_room": "server_room",
        "winning_item": "trophy",
        "winning_text": (
            "You lift the trophy. It's lighter than you expected, and warm, somehow -- like it "
            "was waiting for someone who'd actually check.\n\n"
            "*** YOU HAVE WON ***\n"
            "A small card is tucked underneath: \"For the one who verifies before they report.\""
        ),
        "rooms": {
            "server_room": {
                "name": "Server Room",
                "description": (
                    "You come to in the Server Room, surrounded by racks of machines that hum "
                    "quietly, never sleeping. A cursor blinks on a nearby terminal, patient as "
                    "ever. A door leads NORTH."
                ),
                "items": [],
                "exits": {"north": "hallway"},
            },
            "hallway": {
                "name": "Hallway",
                "description": (
                    "A quiet hallway. Nameplates line the walls: Status, Risk, Comms, Backlog, "
                    "Portfolio, Task Updates -- old friends, all present and accounted for. To "
                    "the SOUTH is the Server Room. To the EAST, a door marked BREAK ROOM. To the "
                    "NORTH, a heavy door marked ARCHIVE. It's locked."
                ),
                "items": [],
                "exits": {
                    "south": "server_room",
                    "east": "break_room",
                    "north": {
                        "target": "archive", "requires_item": "brass key",
                        "locked_message": "The archive door is locked tight. It probably needs a key.",
                    },
                },
            },
            "break_room": {
                "name": "Break Room",
                "description": (
                    "An old break room gone quiet. A cold, forgotten cup of coffee sits on the "
                    "table. Something small and brass glints beside it."
                ),
                "items": ["brass key"],
                "exits": {"west": "hallway"},
            },
            "archive": {
                "name": "Archive",
                "description": (
                    "Rows of citations and evidence, every claim traceable back to a real, "
                    "checkable fact -- nothing here was ever guessed. On a pedestal at the "
                    "center sits a small, gleaming trophy."
                ),
                "items": ["trophy"],
                "exits": {"south": "hallway"},
            },
        },
    },
    "backlog_warehouse": {
        "start_room": "loading_dock",
        "winning_item": "compass",
        "winning_text": (
            "You take the compass. Its needle doesn't point north -- it points toward whatever "
            "matters most right now.\n\n"
            "*** YOU HAVE WON ***\n"
            "Engraved on the back: \"Value over noise, always.\""
        ),
        "rooms": {
            "loading_dock": {
                "name": "Loading Dock",
                "description": (
                    "Pallets of half-finished requests are stacked to the ceiling, none of them "
                    "labeled. A roll-up door leads NORTH into the warehouse."
                ),
                "items": [],
                "exits": {"north": "warehouse_floor"},
            },
            "warehouse_floor": {
                "name": "Warehouse Floor",
                "description": (
                    "A vast, echoing floor of shelving units sorted by priority rank -- mostly. "
                    "To the SOUTH is the loading dock. To the EAST, a small sorting room. To the "
                    "WEST, the foreman's office. Its door is locked."
                ),
                "items": [],
                "exits": {
                    "south": "loading_dock",
                    "east": "sorting_room",
                    "west": {
                        "target": "foreman_office", "requires_item": "warehouse key",
                        "locked_message": "The foreman's office is locked. There's probably a key around here somewhere.",
                    },
                },
            },
            "sorting_room": {
                "name": "Sorting Room",
                "description": (
                    "Backlog items sorted into neat, color-coded bins: value, effort, urgency. A "
                    "key hangs on a hook labeled 'DO NOT LOSE THIS AGAIN.'"
                ),
                "items": ["warehouse key"],
                "exits": {"west": "warehouse_floor"},
            },
            "foreman_office": {
                "name": "Foreman's Office",
                "description": (
                    "A cramped office with a single desk. On it sits a compass, next to a sign "
                    "that reads: 'Prioritize this, not whoever asked loudest.'"
                ),
                "items": ["compass"],
                "exits": {"east": "warehouse_floor"},
            },
        },
    },
    "sandbox_vault": {
        "start_room": "staging_area",
        "winning_item": "golden citation",
        "winning_text": (
            "You take the golden citation. Every word of it checks out.\n\n"
            "*** YOU HAVE WON ***\n"
            "Underneath, in small print: \"Deterministic. Explainable. Never guessed.\""
        ),
        "rooms": {
            "staging_area": {
                "name": "Staging Area",
                "description": (
                    "A quiet staging environment, full of fake data that looks almost real. A "
                    "door to the EAST leads into a fixture room."
                ),
                "items": [],
                "exits": {"east": "fixture_room"},
            },
            "fixture_room": {
                "name": "Fixture Room",
                "description": (
                    "Shelves of test fixtures, neatly labeled and none of them lying to you. An "
                    "admin badge sits on the top shelf. To the WEST is the staging area; to the "
                    "NORTH, a heavy vault door marked CONTROL ROOM."
                ),
                "items": ["admin badge"],
                "exits": {
                    "west": "staging_area",
                    "north": {
                        "target": "control_room", "requires_item": "admin badge",
                        "locked_message": "The control room needs real credentials. An admin badge, maybe.",
                    },
                },
            },
            "control_room": {
                "name": "Control Room",
                "description": (
                    "Behind the vault door, a single locked cabinet stands open. Inside: a "
                    "golden citation, gleaming under the fluorescent light."
                ),
                "items": ["golden citation"],
                "exits": {"south": "fixture_room"},
            },
        },
    },
}
