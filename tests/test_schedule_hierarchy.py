"""The layered schedule's tree, rollups and detail levels (schedule/hierarchy.py). Pure, no DB."""

from datetime import date

from pmo_agents.schedule.hierarchy import build_tree, can_set_parent, rollup, task_state, visible_rows

TODAY = date(2026, 10, 1)


def _t(id, parent=None, start=None, due=None, status="in_progress", title=None):
    return {"id": id, "parent_task_id": parent, "title": title or id, "planned_start_date": start,
            "due_date": due, "status": status, "owner": None}


def _plan():
    # Phase P > deliverables D1, D2 > tasks; plus a flat top-level task X.
    return [
        _t("P", title="Build"),
        _t("D1", "P"), _t("D2", "P"),
        _t("t1", "D1", date(2026, 9, 1), date(2026, 9, 10), "done"),
        _t("t2", "D1", date(2026, 9, 11), date(2026, 10, 20), "in_progress"),
        _t("t3", "D2", date(2026, 10, 5), date(2026, 11, 1), "not_started"),
        _t("X", None, date(2026, 12, 1), date(2026, 12, 2), "not_started"),
    ]


def _ids(rows):
    return [r["task"]["id"] for r in rows]


def test_each_detail_level_shows_one_more_level():
    roots = build_tree(_plan())
    assert _ids(visible_rows(roots, "high", today=TODAY)) == ["P", "X"]
    assert _ids(visible_rows(roots, "more", today=TODAY)) == ["P", "D1", "D2", "X"]
    assert _ids(visible_rows(roots, "all", today=TODAY)) == ["P", "D1", "t1", "t2", "D2", "t3", "X"]


def test_one_line_can_be_opened_or_closed_on_top_of_the_level():
    roots = build_tree(_plan())
    assert _ids(visible_rows(roots, "high", opened={"P"}, today=TODAY)) == ["P", "D1", "D2", "X"]
    assert _ids(visible_rows(roots, "all", closed={"D1"}, today=TODAY)) == ["P", "D1", "D2", "t3", "X"]


def test_a_parent_rolls_up_dates_and_the_most_urgent_status():
    roots = build_tree(_plan())
    phase = rollup(roots[0], TODAY)
    assert (phase["start"], phase["end"]) == (date(2026, 9, 1), date(2026, 11, 1))
    assert phase["state"] == "in_progress" and phase["task_count"] == 3

    late = build_tree(_plan()[:4] + [_t("t2", "D1", date(2026, 9, 11), date(2026, 9, 20), "in_progress")])
    assert rollup(late[0], TODAY)["state"] == "late"


def test_a_parents_own_date_is_kept_and_flagged_when_it_disagrees_with_the_rollup():
    tasks = _plan()
    tasks[0] = _t("P", due=date(2026, 10, 15), title="Build")
    phase = rollup(build_tree(tasks)[0], TODAY)
    assert phase["own_end"] == date(2026, 10, 15) and phase["end"] == date(2026, 11, 1) and phase["disagrees"]


def test_unfinished_work_past_its_due_date_is_late_and_done_or_cancelled_work_is_not():
    assert task_state({"status": "in_progress", "due_date": date(2026, 9, 1)}, TODAY) == "late"
    assert task_state({"status": "done", "due_date": date(2026, 9, 1)}, TODAY) == "done"
    assert task_state({"status": "cancelled", "due_date": date(2026, 9, 1)}, TODAY) == "cancelled"
    assert task_state({"status": "blocked", "due_date": None}, TODAY) == "blocked"


def test_a_flat_plan_shows_every_line_at_every_level():
    flat = [_t("a", None, date(2026, 10, 1), date(2026, 10, 2)), _t("b", None, date(2026, 10, 3), date(2026, 10, 4))]
    roots = build_tree(flat)
    assert _ids(visible_rows(roots, "high", today=TODAY)) == _ids(visible_rows(roots, "all", today=TODAY)) == ["a", "b"]


def test_a_missing_parent_or_a_cycle_never_hides_work():
    tasks = [_t("a", "gone"), _t("b", "c"), _t("c", "b")]
    shown = _ids(visible_rows(build_tree(tasks), "all", today=TODAY))
    assert sorted(shown) == ["a", "b", "c"]


def test_deeper_plans_are_shown_at_the_third_level():
    tasks = [_t("l1"), _t("l2", "l1"), _t("l3", "l2"), _t("l4", "l3")]
    rows = visible_rows(build_tree(tasks), "all", today=TODAY)
    assert [(r["task"]["id"], r["depth"]) for r in rows] == [("l1", 0), ("l2", 1), ("l3", 2), ("l4", 2)]


def test_moving_a_line_refuses_cycles_self_and_a_fourth_level():
    tasks = _plan()
    assert can_set_parent(tasks, "X", "D1") is None
    assert can_set_parent(tasks, "X", None) is None
    assert "itself" in can_set_parent(tasks, "P", "P")
    assert "own sub-lines" in can_set_parent(tasks, "P", "t1")
    assert "three levels" in can_set_parent(tasks, "X", "t1")        # X would be a fourth level
    assert "three levels" in can_set_parent(tasks, "D2", "D1")       # D2's task would be a fourth level
    assert "this project" in can_set_parent(tasks, "X", "elsewhere")
