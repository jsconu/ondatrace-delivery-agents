"""Source observations cannot replace a field established by an active approved decision.

Keep the supplied values in task_sources; this helper affects only canonical task fields.
The shared portfolio lock orders imports with acceptance and propagation before task row locks.
"""


def lock_source_refresh(conn, project_id: str) -> str:
    project = conn.execute('SELECT org_id FROM projects WHERE id = %s', (project_id,)).fetchone()
    if project is None:
        raise ValueError('The source project no longer exists')
    org_id = str(project['org_id'])
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('portfolio-findings:' + org_id,))
    return org_id


def approved_task_fields(conn, org_id: str, project_id: str, task_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT applied_change->>'field' AS field FROM decision_records "
        "WHERE org_id = %s AND project_id = %s AND status = 'active' "
        "AND applied_change->>'target_type' = 'task' AND applied_change->>'target_id' = %s",
        (org_id, project_id, task_id),
    ).fetchall()
    return {r['field'] for r in rows if r['field'] in ('owner', 'status', 'due_date', 'planned_start_date')}


def retain_approved_fields(conn, org_id: str, project_id: str, task: dict, values: dict) -> dict:
    """Use current canonical values for fields with an active applied task decision.

    The caller holds the portfolio lock and the task row lock. Neither proposal confidence nor
    an accepted unsupported proposal supplies this authority. A superseding approval still wins.
    """
    approved = approved_task_fields(conn, org_id, project_id, str(task['id']))
    result = dict(values)
    for field in approved & result.keys():
        result[field] = task[field]
    return result
