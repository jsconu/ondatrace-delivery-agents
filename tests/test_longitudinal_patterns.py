from datetime import datetime, timedelta, timezone
from pmo_agents.portfolio_intelligence.longitudinal_patterns import Trajectories, _connections


def record(n, value, *, project='A', field='due_date', day=None, target='task-A'):
    return dict(id=f'{project}-{n}', project_id=project, project_name=project, target_type='task',
                target_id=target, field_name=field, proposed_value=value, decision_id=f'd-{project}-{n}',
                reviewed_at=datetime(2020, 1, 1, tzinfo=timezone.utc)+timedelta(days=n*30 if day is None else day))


def test_years_of_history_survive_bounded_presentation():
    acc = Trajectories()
    for n in range(2000):
        acc.add(record(n, (datetime(2020,1,1)+timedelta(days=n)).date().isoformat(), day=n))
    p = acc.patterns()[0]
    assert p['net_days'] == 1999 and p['sample_count'] == 2000 and p['later_count'] == 1999
    assert len(acc.timeline) == 100 and len(p['citations']) == 9
    assert p['citations'][0]['id'] == 'A-0' and p['first_value'] == '2020-01-01'
    assert sum(acc.quarters.values()) == 2000


def test_unchanged_approvals_and_short_bursts_are_not_long_term_patterns():
    acc = Trajectories()
    for n in range(4):
        acc.add(record(n, '2026-10-01'))
    assert acc.patterns() == []
    burst = Trajectories()
    for n in range(3):
        burst.add(record(n, f'2026-10-0{n+1}', day=n))
    assert burst.patterns() == []


def test_date_recovery_and_net_movement_are_distinct():
    acc = Trajectories()
    for n, value in enumerate(['2026-10-01','2026-10-15','2026-10-29','2026-10-08']):
        acc.add(record(n, value))
    p = acc.patterns()[0]
    assert p['later_count'] == 2 and p['earlier_count'] == 1 and p['net_days'] == 7
    assert p['status'] == 'observation'


def test_entities_never_merge_just_because_field_and_name_match():
    acc = Trajectories()
    for n in range(3):
        acc.add(record(n, f'2026-10-0{n+1}', target=f'different-{n}'))
    assert acc.patterns() == []


def test_ownership_changes_are_not_classified_as_schedule_delay():
    acc = Trajectories()
    for n, name in enumerate(['Alice', 'Bob', 'Alice']):
        acc.add(record(n, name, field='owner'))
    p = acc.patterns()[0]
    assert p['kind'] == 'ownership_changes' and p['net_days'] is None and p['change_count'] == 2


def test_connections_require_distinct_projects_and_remain_candidates():
    acc = Trajectories()
    for project in ['A','B']:
        for n in range(3):
            acc.add(record(n, f'2026-10-0{n+1}', project=project))
    cs = _connections(acc.patterns())
    assert len(cs) == 1 and len(cs[0]['projects']) == 2 and cs[0]['status'] == 'candidate'
    assert _connections([acc.patterns()[0], acc.patterns()[0]]) == []


def test_ambiguous_dates_do_not_turn_into_facts_or_counts():
    acc = Trajectories()
    for n, value in enumerate(['next Monday', {'date':'2026-10-01'}, None, '10/11/26']):
        acc.add(record(n, value))
    assert acc.approval_count == 0 and acc.patterns() == []


def test_sparse_quarters_do_not_invent_zero_activity():
    acc = Trajectories()
    acc.add(record(0, '2026-10-01', day=0))
    acc.add(record(1, '2026-11-01', day=400))
    assert dict(acc.quarters) == {'2020 Q1': 1, '2021 Q1': 1}


def test_pattern_identity_survives_rebuild_and_changes_with_new_evidence():
    def build(count):
        acc = Trajectories()
        for n in range(count):
            acc.add(record(n, f'2026-10-0{n+1}'))
        return acc.patterns()[0]['key']
    assert build(3) == build(3) and build(3) != build(4)
