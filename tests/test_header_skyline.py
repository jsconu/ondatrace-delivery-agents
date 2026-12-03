from webapp.header_skyline import GROUND_Y, VIEWBOX_HEIGHT, compute_header_skyline


def test_empty_project_list_returns_no_buildings():
    result = compute_header_skyline([])
    assert result == {
        "buildings": [], "total_width": 0.0,
        "viewbox_height": VIEWBOX_HEIGHT, "ground_y": GROUND_Y,
    }


def test_result_always_carries_the_real_drawing_area_constants():
    """The template reads viewbox_height/ground_y off this dict rather than hardcoding them --
    confirms they're the real module constants, not independently duplicated numbers."""
    result = compute_header_skyline([{"id": "p1", "name": "Solo", "status": "on_track"}])
    assert result["viewbox_height"] == VIEWBOX_HEIGHT
    assert result["ground_y"] == GROUND_Y


def test_a_single_project_uses_the_max_building_width():
    result = compute_header_skyline([{"id": "p1", "name": "Solo", "status": "on_track"}])
    assert len(result["buildings"]) == 1
    b = result["buildings"][0]
    assert b["width"] == 26  # capped at max_building_width, not stretched to fill max_total_width
    assert b["x"] == 0
    assert b["y"] == GROUND_Y - b["height"]  # absolute top-left y, sitting flush on the ground line


def test_status_maps_to_the_right_color_and_label():
    projects = [
        {"id": "p1", "name": "A", "status": "on_track"},
        {"id": "p2", "name": "B", "status": "at_risk"},
        {"id": "p3", "name": "C", "status": "off_track"},
        {"id": "p4", "name": "D", "status": "insufficient_data"},
        {"id": "p5", "name": "E", "status": None},
    ]
    result = compute_header_skyline(projects)
    by_id = {b["id"]: b for b in result["buildings"]}
    assert by_id["p1"]["color"] == "#065f46" and by_id["p1"]["status_label"] == "On track"
    assert by_id["p2"]["color"] == "#92400e" and by_id["p2"]["status_label"] == "At risk"
    assert by_id["p3"]["color"] == "#991b1b" and by_id["p3"]["status_label"] == "Off track"
    assert by_id["p4"]["color"] == "#374151" and by_id["p4"]["status_label"] == "Insufficient data"
    assert by_id["p5"]["color"] == "#9ca3af" and by_id["p5"]["status_label"] == "No status yet"


def test_buildings_never_overlap():
    projects = [{"id": f"p{i}", "name": f"Project {i}", "status": "on_track"} for i in range(8)]
    result = compute_header_skyline(projects)
    buildings = result["buildings"]
    for i in range(len(buildings) - 1):
        assert buildings[i]["x"] + buildings[i]["width"] <= buildings[i + 1]["x"]


def test_many_projects_shrink_width_to_fit_the_total_budget():
    projects = [{"id": f"p{i}", "name": f"Project {i}", "status": "on_track"} for i in range(20)]
    result = compute_header_skyline(projects, max_total_width=320)
    assert result["buildings"][0]["width"] <= 26  # never exceeds max_building_width
    assert result["total_width"] <= 320 + 1  # a small rounding allowance, never wildly over


def test_width_never_shrinks_below_the_readable_floor_even_when_that_overflows_the_budget():
    """A pathologically large count would make buildings unreadably thin if width kept shrinking
    forever -- the floor takes priority over strictly fitting max_total_width. Capping the actual
    project COUNT fed in here is the caller's job (e.g. a DB LIMIT), not this function's."""
    projects = [{"id": f"p{i}", "name": f"Project {i}", "status": "on_track"} for i in range(100)]
    result = compute_header_skyline(projects, max_total_width=320, min_building_width=10)
    assert all(b["width"] == 10 for b in result["buildings"])


def test_height_is_deterministic_per_project_id_not_random_each_call():
    project = {"id": "stable-id-123", "name": "Stable", "status": "on_track"}
    height_1 = compute_header_skyline([project])["buildings"][0]["height"]
    height_2 = compute_header_skyline([project])["buildings"][0]["height"]
    assert height_1 == height_2


def test_height_stays_within_the_drawing_area():
    projects = [{"id": f"p{i}", "name": f"Project {i}", "status": "on_track"} for i in range(30)]
    result = compute_header_skyline(projects)
    for b in result["buildings"]:
        assert 10 <= b["height"] <= 34


def test_narrow_buildings_get_a_single_centered_window_column():
    projects = [{"id": f"p{i}", "name": f"Project {i}", "status": "on_track"} for i in range(30)]
    result = compute_header_skyline(projects, max_total_width=100, min_building_width=10, max_building_width=10)
    b = result["buildings"][0]
    assert b["width"] < 14
    # Window x is ABSOLUTE (offset by the building's own x, minus 1 to center the 2px square) --
    # b["x"] == 0 for the first building, so this collapses to the same relative check either way.
    x_positions = {w["x"] for w in b["windows"]}
    assert x_positions == {round(b["x"] + b["width"] * 0.5 - 1, 1)}


def test_window_coordinates_are_absolute_not_relative_to_the_building():
    """A building with a non-zero x is the real proof windows are absolute -- for the first
    building (x=0) absolute and relative coordinates are indistinguishable."""
    projects = [{"id": "p1", "name": "First", "status": "on_track"}, {"id": "p2", "name": "Second", "status": "on_track"}]
    result = compute_header_skyline(projects, max_total_width=100)
    second = result["buildings"][1]
    assert second["x"] > 0
    for w in second["windows"]:
        assert w["x"] >= second["x"]  # an absolute coordinate must be at or past the building's own x
        assert w["y"] >= second["y"]  # same for y, relative to the ground-anchored building top


def test_wide_buildings_get_two_window_columns():
    result = compute_header_skyline([{"id": "p1", "name": "Wide", "status": "on_track"}], max_building_width=26)
    b = result["buildings"][0]
    assert b["width"] >= 14
    x_positions = {w["x"] for w in b["windows"]}
    assert len(x_positions) == 2
