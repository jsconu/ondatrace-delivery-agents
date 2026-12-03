"""BACKLOG.md item 7: which milestone(s) a task is upstream of, via the same forward-dependency
traversal Risk Agent's own dependency-chain detector already uses. Pure function, no DB."""

from pmo_agents.schedule.milestone_impact import compute_upstream_milestones


def _task(task_id, milestone_id=None, milestone_name=None):
    return {"id": task_id, "linked_milestone_id": milestone_id, "linked_milestone_name": milestone_name}


def test_a_task_with_no_link_and_no_dependents_has_no_upstream_milestones():
    tasks = [_task("a")]

    assert compute_upstream_milestones("a", tasks, []) == []


def test_a_tasks_own_direct_link_counts():
    tasks = [_task("a", "m1", "Launch")]

    assert compute_upstream_milestones("a", tasks, []) == [{"milestone_id": "m1", "milestone_name": "Launch"}]


def test_a_downstream_dependents_link_is_found_even_when_the_task_itself_has_none():
    tasks = [_task("a"), _task("b", "m1", "Launch")]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]  # b depends on a

    assert compute_upstream_milestones("a", tasks, dependencies) == [{"milestone_id": "m1", "milestone_name": "Launch"}]


def test_walks_multiple_hops_forward_through_a_chain():
    tasks = [_task("a"), _task("b"), _task("c", "m1", "Launch")]
    dependencies = [
        {"task_id": "b", "depends_on_task_id": "a"},
        {"task_id": "c", "depends_on_task_id": "b"},
    ]

    assert compute_upstream_milestones("a", tasks, dependencies) == [{"milestone_id": "m1", "milestone_name": "Launch"}]


def test_a_predecessor_is_never_considered_upstream_of_a_task_that_depends_on_it():
    """Direction matters: walking from a task must only ever go FORWARD (to its dependents), never
    backward to what it depends on."""
    tasks = [_task("a", "m1", "Launch"), _task("b")]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]  # b depends on a

    assert compute_upstream_milestones("b", tasks, dependencies) == []


def test_multiple_distinct_downstream_milestones_are_all_returned_deduplicated():
    tasks = [
        _task("a"),
        _task("b", "m1", "Launch"),
        _task("c", "m2", "GA"),
        _task("d", "m1", "Launch"),  # same milestone as b -- must not duplicate
    ]
    dependencies = [
        {"task_id": "b", "depends_on_task_id": "a"},
        {"task_id": "c", "depends_on_task_id": "a"},
        {"task_id": "d", "depends_on_task_id": "a"},
    ]

    result = compute_upstream_milestones("a", tasks, dependencies)

    assert result == [{"milestone_id": "m1", "milestone_name": "Launch"}, {"milestone_id": "m2", "milestone_name": "GA"}]


def test_a_dependency_cycle_does_not_loop_forever():
    tasks = [_task("a"), _task("b", "m1", "Launch")]
    dependencies = [
        {"task_id": "b", "depends_on_task_id": "a"},
        {"task_id": "a", "depends_on_task_id": "b"},  # a depends on b too -- a cycle
    ]

    assert compute_upstream_milestones("a", tasks, dependencies) == [{"milestone_id": "m1", "milestone_name": "Launch"}]


def test_an_unknown_task_id_with_no_matching_row_is_handled_gracefully():
    assert compute_upstream_milestones("ghost", [_task("a", "m1", "Launch")], []) == []
