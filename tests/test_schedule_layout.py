from datetime import date

from pmo_agents.schedule.layout import compute_dependency_edges, compute_timeline_layout


def test_two_task_chain_positions_across_full_date_range():
    rows = [
        {
            "label": "Task A", "row_data": {"id": "a"},
            "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 10), "status": "done"}],
            "markers": [],
        },
        {
            "label": "Task B", "row_data": {"id": "b"},
            "bars": [{"start": date(2026, 1, 10), "end": date(2026, 1, 20), "status": "in_progress"}],
            "markers": [],
        },
    ]
    result = compute_timeline_layout(rows)

    assert result["has_data"] is True
    assert result["range_start"] == date(2026, 1, 1)
    assert result["range_end"] == date(2026, 1, 20)
    assert len(result["positioned_rows"]) == 2
    a_bar = result["positioned_rows"][0]["bars"][0]
    b_bar = result["positioned_rows"][1]["bars"][0]
    assert a_bar["x"] == 0
    assert a_bar["x"] + a_bar["width"] == b_bar["x"]
    assert b_bar["x"] + b_bar["width"] == 1000  # CHART_WIDTH
    assert result["unscheduled_rows"] == []


def test_task_with_only_one_date_degrades_to_point_not_dropped():
    rows = [
        {
            "label": "Task A", "row_data": {"id": "a"},
            "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 20)}],
            "markers": [],
        },
        {
            "label": "Task B (only due date)", "row_data": {"id": "b"},
            "bars": [{"start": None, "end": date(2026, 1, 10)}],
            "markers": [],
        },
    ]
    result = compute_timeline_layout(rows)

    assert result["has_data"] is True
    assert len(result["positioned_rows"]) == 2
    b_bar = result["positioned_rows"][1]["bars"][0]
    assert b_bar["width"] > 0  # min-width floor kept it visible, not zero/negative


def test_task_with_no_dates_lands_in_unscheduled_rows():
    rows = [
        {"label": "Dated task", "row_data": {"id": "a"},
         "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 10)}], "markers": []},
        {"label": "Undated task", "row_data": {"id": "b"}, "bars": [{"start": None, "end": None}], "markers": []},
    ]
    result = compute_timeline_layout(rows)

    assert len(result["positioned_rows"]) == 1
    assert len(result["unscheduled_rows"]) == 1
    assert result["unscheduled_rows"][0]["label"] == "Undated task"


def test_zero_duration_task_gets_minimum_bar_width():
    rows = [
        {"label": "Long task", "row_data": {"id": "a"},
         "bars": [{"start": date(2026, 1, 1), "end": date(2026, 2, 1)}], "markers": []},
        {"label": "Same-day task", "row_data": {"id": "b"},
         "bars": [{"start": date(2026, 1, 15), "end": date(2026, 1, 15)}], "markers": []},
    ]
    result = compute_timeline_layout(rows)

    zero_dur_bar = result["positioned_rows"][1]["bars"][0]
    assert zero_dur_bar["width"] > 0


def test_no_data_at_all_returns_has_data_false():
    result = compute_timeline_layout([])
    assert result["has_data"] is False
    assert result["positioned_rows"] == []
    assert result["unscheduled_rows"] == []


def test_milestone_marker_positions_correctly():
    rows = [
        {"label": "Task A", "row_data": {"id": "a"},
         "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 20)}], "markers": []},
        {"label": "Launch", "row_data": {"id": "m1", "kind": "milestone"},
         "bars": [], "markers": [{"date": date(2026, 1, 20), "status": "planned"}]},
    ]
    result = compute_timeline_layout(rows)

    milestone_row = result["positioned_rows"][1]
    assert milestone_row["markers"][0]["x"] == 1000  # at range_end
    assert milestone_row["markers"][0]["status"] == "planned"


def test_dependency_edge_resolves_to_predecessor_successor_coordinates():
    rows = [
        {"label": "Task A", "row_data": {"id": "a"},
         "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 10)}], "markers": []},
        {"label": "Task B", "row_data": {"id": "b"},
         "bars": [{"start": date(2026, 1, 10), "end": date(2026, 1, 20)}], "markers": []},
    ]
    layout = compute_timeline_layout(rows)
    edges = compute_dependency_edges([{"task_id": "b", "depends_on_task_id": "a"}], layout["positioned_rows"])

    assert len(edges) == 1
    a_bar = layout["positioned_rows"][0]["bars"][0]
    b_bar = layout["positioned_rows"][1]["bars"][0]
    assert edges[0]["x1"] == a_bar["x"] + a_bar["width"]
    assert edges[0]["x2"] == b_bar["x"]


def test_dependency_edge_referencing_unscheduled_task_is_omitted():
    rows = [
        {"label": "Task A", "row_data": {"id": "a"},
         "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 10)}], "markers": []},
    ]
    layout = compute_timeline_layout(rows)
    edges = compute_dependency_edges(
        [{"task_id": "does-not-exist", "depends_on_task_id": "a"}], layout["positioned_rows"]
    )

    assert edges == []


def test_gridlines_are_weekly_for_a_short_range_and_span_it():
    rows = [{"label": "Task A", "row_data": {"id": "a"},
             "bars": [{"start": date(2026, 1, 1), "end": date(2026, 1, 15)}], "markers": []}]

    result = compute_timeline_layout(rows)

    assert result["gridlines"][0] == {"x": 0, "label": "Jan 01"}
    assert result["gridlines"][1]["x"] == 500  # 7 of 14 days in
    assert result["gridlines"][-1]["x"] <= 1000


def test_gridlines_are_monthly_for_a_long_range():
    rows = [{"label": "Task A", "row_data": {"id": "a"},
             "bars": [{"start": date(2026, 1, 1), "end": date(2026, 7, 1)}], "markers": []}]

    result = compute_timeline_layout(rows)

    # 181 days total -- monthly (30-day) steps means far fewer gridlines than a weekly cadence would
    assert len(result["gridlines"]) < 10


def test_no_data_returns_empty_gridlines():
    result = compute_timeline_layout([{"label": "Task A", "row_data": {"id": "a"}, "bars": [], "markers": []}])

    assert result["gridlines"] == []
