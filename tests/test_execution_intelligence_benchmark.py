"""Fast benchmark for Ondatrace's core execution-intelligence boundaries.

These cases intentionally mix positive and negative examples. The goal is not feature count; it is
catching consequential relationships without manufacturing connections from weak similarity.
"""
from datetime import date

from pmo_agents.portfolio_intelligence.claims import compare_claims, normalize_claim
from pmo_agents.portfolio_intelligence.execution_graph import infer_relationships

TODAY = date(2026, 10, 1)


def _dep(**overrides):
    row = dict(
        id='d1', source_org_id='o', target_org_id='o',
        source_project_id='a', target_project_id='b',
        source_task_id='ta', target_task_id='tb',
        source_project_name='Platform', target_project_name='Customer Launch',
        source_title='SSO ready', target_title='Go live',
        source_status='in_progress', target_status='in_progress',
    )
    row.update(overrides)
    return row


def _alloc(id, project, name='Alex Smith', **overrides):
    row = dict(
        id=id, project_id=project, project_name=project, org_id='o',
        person_name=name, hours_per_week=20, start_date=TODAY, end_date=None,
    )
    row.update(overrides)
    return row


def _commitment(id, project, message='m1', value='2026-10-20'):
    return dict(
        id=id, project_id=project, project_name=project,
        normalized_value=value, source_kind='salesforce',
        evidence_refs=[{'message_id': message, 'source': 'salesforce'}],
    )


def _claim(predicate, value, *, subject='project', scope='current', as_of=None):
    normalized = normalize_claim(
        predicate, value,
        period_start=as_of if as_of else None,
        period_end=as_of if as_of else None,
    )
    row = dict(org_id='o', subject_type='project', subject_id=subject, **normalized)
    if scope != 'current':
        row['comparison_scope'] = scope
    return row


def test_execution_intelligence_benchmark():
    cases = []

    cases.append((
        'explicit cross-project task dependency',
        len(infer_relationships([_dep()], [], today=TODAY)) == 1,
    ))
    cases.append((
        'completed prerequisite does not create live relationship',
        infer_relationships([_dep(source_status='done')], [], today=TODAY) == [],
    ))
    cases.append((
        'cross-org dependency is rejected',
        infer_relationships([_dep(target_org_id='other')], [], today=TODAY) == [],
    ))
    cases.append((
        'exact normalized shared person is reviewable',
        len(infer_relationships([], [_alloc('a1', 'a'), _alloc('b1', 'b', name='  ALEX   Smith ')], today=TODAY)) == 1,
    ))
    cases.append((
        'fuzzy person-name similarity does not create relationship',
        infer_relationships([], [_alloc('a1', 'a'), _alloc('b1', 'b', name='Alex S')], today=TODAY) == [],
    ))
    cases.append((
        'same email can connect different display names for review',
        len(infer_relationships(
            [], [
                _alloc('a1e', 'a', name='Alex Smith', person_email='alex@example.com'),
                _alloc('b1e', 'b', name='Alexander Smith', person_email='ALEX@example.com'),
            ],
            today=TODAY,
        )) == 1,
    ))
    cases.append((
        'same name with different emails does not create shared-person relationship',
        infer_relationships(
            [], [
                _alloc('a2e', 'a', name='Alex Smith', person_email='alex.one@example.com'),
                _alloc('b2e', 'b', name='Alex Smith', person_email='alex.two@example.com'),
            ],
            today=TODAY,
        ) == [],
    ))
    cases.append((
        'same source and same commitment can propose shared obligation',
        len(infer_relationships([], [], [_commitment('c1', 'a'), _commitment('c2', 'b')], today=TODAY)) == 1,
    ))
    cases.append((
        'same date from different sources does not imply shared obligation',
        infer_relationships(
            [], [], [_commitment('c1', 'a', message='m1'), _commitment('c2', 'b', message='m2')],
            today=TODAY,
        ) == [],
    ))
    cases.append((
        'feasible delivery after customer promise is a commitment conflict',
        compare_claims(
            _claim('earliest_delivery_date', '2026-10-22'),
            _claim('committed_delivery_date', '2026-10-20'),
        ) == 'delivery_commitment',
    ))
    cases.append((
        'project target after customer promise is a plan/commitment gap',
        compare_claims(
            _claim('target_completion_date', '2026-10-22'),
            _claim('committed_delivery_date', '2026-10-20'),
        ) == 'commitment_plan_gap',
    ))
    cases.append((
        'forecast before feasibility bound is not treated as hard contradiction',
        compare_claims(
            _claim('earliest_delivery_date', '2026-10-22'),
            _claim('target_completion_date', '2026-10-20'),
        ) is None,
    ))
    cases.append((
        'task planned start after due date is inconsistent',
        compare_claims(
            _claim('planned_start_date', '2026-10-22'),
            _claim('due_date', '2026-10-20'),
        ) == 'schedule_order',
    ))

    cases.append((
        'equivalent explicit progress notation does not manufacture a conflict',
        compare_claims(
            _claim('percent_complete', '50%', as_of='2026-10-02'),
            _claim('percent_complete', '50.0 percent', as_of='2026-10-02'),
        ) is None,
    ))
    cases.append((
        'different explicit progress readings remain reviewable',
        compare_claims(
            _claim('percent_complete', '50%', as_of='2026-10-02'),
            _claim('percent_complete', '65 percent', as_of='2026-10-02'),
        ) == 'value',
    ))

    cases.append((
        'progress readings from different dates are not manufactured into a conflict',
        compare_claims(
            _claim('percent_complete', '50%', as_of='2026-10-01'),
            _claim('percent_complete', '65 percent', as_of='2026-10-02'),
        ) is None,
    ))

    cases.append((
        'equivalent budget notation does not manufacture a conflict',
        compare_claims(
            _claim('budget_estimate', '$500k'),
            _claim('budget_estimate', 'USD 500,000'),
        ) is None,
    ))
    cases.append((
        'different explicit budget currencies remain reviewable',
        compare_claims(
            _claim('budget_estimate', '$500k'),
            _claim('budget_estimate', 'EUR 500,000'),
        ) == 'value',
    ))

    cases.append((
        'estimate above explicit approved budget is a constraint gap',
        compare_claims(
            _claim('budget_estimate', '$525k'),
            _claim('approved_budget', 'USD 500,000'),
        ) == 'budget_constraint',
    ))
    cases.append((
        'cross-currency estimate is not compared with approved budget',
        compare_claims(
            _claim('budget_estimate', 'EUR 525,000'),
            _claim('approved_budget', 'USD 500,000'),
        ) is None,
    ))

    failed = [name for name, passed in cases if not passed]
    assert not failed, 'Execution intelligence benchmark failures: ' + '; '.join(failed)
