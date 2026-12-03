"""Dependency-free boundary tests; also run directly with stdlib unittest."""
from datetime import date
import unittest

from pmo_agents.portfolio_intelligence.execution_graph import infer_relationships

TODAY = date(2026, 9, 30)


def dep(**overrides):
    row = dict(id='d', source_org_id='o', target_org_id='o', source_project_id='a', target_project_id='b',
               source_task_id='ta', target_task_id='tb', source_project_name='API', target_project_name='Launch',
               source_title='API ready', target_title='Go live', source_status='blocked', target_status='in_progress')
    row.update(overrides)
    return row


def alloc(id, project, **overrides):
    return dict(dict(id=id, project_id=project, project_name=project, org_id='o', person_name='Alex Smith',
                     hours_per_week=10, start_date=TODAY, end_date=None), **overrides)


def commitment(id, project, message='m1', value='2026-10-31', **overrides):
    return dict(dict(
        id=id, project_id=project, project_name=project, normalized_value=value,
        source_kind='salesforce',
        evidence_refs=[{'message_id': message, 'source': 'salesforce'}],
    ), **overrides)


class ExecutionGraphInferenceTests(unittest.TestCase):
    def test_prerequisite_flows_to_dependent_and_duplicate_evidence_deduplicates(self):
        c, = infer_relationships([dep(), dep()], [], today=TODAY)
        self.assertEqual((c['source_project_id'], c['target_project_id']), ('a', 'b'))
        self.assertIn('Go live depends on API: API ready', c['description'])
        self.assertEqual(c['evidence_refs'][0]['source_task_id'], 'ta')
        self.assertNotIn('status', c)  # inference never claims verified state

    def test_same_project_and_other_org_dependencies_are_excluded(self):
        for patch in ({'target_project_id': 'a'}, {'target_org_id': 'elsewhere'}):
            self.assertEqual(infer_relationships([dict(dep(), **patch)], [], today=TODAY), [])

    def test_done_and_cancelled_endpoints_do_not_propagate(self):
        for endpoint in ('source_status', 'target_status'):
            for state in ('done', 'cancelled'):
                self.assertEqual(infer_relationships([dict(dep(), **{endpoint: state})], [], today=TODAY), [])

    def test_resource_names_are_exact_normalized_matches_with_lower_confidence(self):
        a, b = alloc('1', 'a'), alloc('2', 'b', person_name='  ALEX   Smith ')
        c, = infer_relationships([], [b, a], today=TODAY)
        d, = infer_relationships([dep()], [], today=TODAY)
        self.assertLess(c['confidence'], d['confidence'])
        self.assertIn('different people', c['assumptions'][0])
        self.assertIn('do not establish overload', c['assumptions'][1])
        self.assertEqual(c, infer_relationships([], [a, b], today=TODAY)[0])

    def test_active_interval_is_inclusive_and_positive(self):
        for patch in ({'start_date': '2026-10-01'}, {'end_date': '2026-09-29'}, {'hours_per_week': 0}):
            self.assertEqual(infer_relationships([], [alloc('1', 'a'), alloc('2', 'b', **patch)], today=TODAY), [])
        self.assertEqual(len(infer_relationships([], [alloc('1', 'a'), alloc('2', 'b', end_date=TODAY)], today=TODAY)), 1)

    def test_allocations_do_not_cross_orgs_or_fuzzy_match_names(self):
        for patch in ({'org_id': 'other'}, {'person_name': 'Alex S'}, {'person_name': '  '}):
            self.assertEqual(infer_relationships([], [alloc('1', 'a'), alloc('2', 'b', **patch)], today=TODAY), [])
        self.assertEqual(infer_relationships([], [alloc('1', 'a'), alloc('2', 'a')], today=TODAY), [])


    def test_shared_commitment_requires_same_source_message_and_normalized_date(self):
        c, = infer_relationships([], [], [commitment('c1', 'a'), commitment('c2', 'b')], today=TODAY)
        self.assertEqual(c['relationship_type'], 'shared_commitment')
        self.assertEqual({c['source_project_id'], c['target_project_id']}, {'a', 'b'})
        self.assertEqual(c['confidence'], .75)
        self.assertEqual({r['message_id'] for r in c['evidence_refs']}, {'m1'})
        self.assertIn('shared message and date do not prove', c['assumptions'][0].lower())

    def test_matching_commitment_dates_without_shared_source_do_not_link_projects(self):
        claims = [commitment('c1', 'a', message='m1'), commitment('c2', 'b', message='m2')]
        self.assertEqual(infer_relationships([], [], claims, today=TODAY), [])

    def test_same_source_with_different_commitment_dates_does_not_link_projects(self):
        claims = [commitment('c1', 'a', value='2026-10-31'), commitment('c2', 'b', value='2026-11-15')]
        self.assertEqual(infer_relationships([], [], claims, today=TODAY), [])

    def test_changed_resource_identity_needs_a_different_inference(self):
        original = infer_relationships([], [alloc('1', 'a'), alloc('2', 'b')], today=TODAY)[0]
        changed = infer_relationships([], [alloc('1', 'a', person_name='Pat'), alloc('2', 'b', person_name='Pat')], today=TODAY)[0]
        self.assertNotEqual(original['inference_key'], changed['inference_key'])


if __name__ == '__main__':
    unittest.main()



def test_multiple_dependencies_between_same_project_pair_become_one_reviewable_connection():
    rows = [
        dep(id='d1', source_task_id='ta1', target_task_id='tb1', source_title='API ready', target_title='Go live'),
        dep(id='d2', source_task_id='ta2', target_task_id='tb2', source_title='Security approved', target_title='Production cutover'),
    ]
    candidates = infer_relationships(rows, [], today=TODAY)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate['relationship_type'] == 'dependency'
    assert len(candidate['evidence_refs']) == 2
    assert {r['dependency_id'] for r in candidate['evidence_refs']} == {'d1', 'd2'}
    assert '2 active cross-project task dependencies' in candidate['description']


def test_changed_dependency_bundle_requires_fresh_relationship_review():
    first = infer_relationships([dep(id='d1')], [], today=TODAY)[0]
    expanded = infer_relationships(
        [dep(id='d1'), dep(id='d2', source_task_id='ta2', target_task_id='tb2')],
        [], today=TODAY,
    )[0]
    assert first['inference_key'] != expanded['inference_key']



def test_multiple_allocations_for_same_person_and_project_pair_become_one_connection():
    rows = [
        alloc('1', 'a', hours_per_week=5),
        alloc('2', 'a', hours_per_week=7),
        alloc('3', 'b', hours_per_week=10),
        alloc('4', 'b', hours_per_week=3),
    ]
    candidates = infer_relationships([], rows, today=TODAY)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate['relationship_type'] == 'shared_resource'
    assert len(candidate['evidence_refs']) == 4
    assert {r['allocation_id'] for r in candidate['evidence_refs']} == {'1', '2', '3', '4'}


def test_different_shared_people_between_same_projects_remain_separate_hypotheses():
    rows = [
        alloc('1', 'a', person_name='Alex Smith'),
        alloc('2', 'b', person_name='Alex Smith'),
        alloc('3', 'a', person_name='Pat Lee'),
        alloc('4', 'b', person_name='Pat Lee'),
    ]
    candidates = infer_relationships([], rows, today=TODAY)
    assert len(candidates) == 2
    assert all(c['relationship_type'] == 'shared_resource' for c in candidates)



def test_shared_resource_email_identity_is_stronger_than_name_only():
    name_only = infer_relationships(
        [], [alloc('1', 'a'), alloc('2', 'b')], today=TODAY
    )[0]
    email_backed = infer_relationships(
        [], [
            alloc('3', 'a', person_email='Alex@Example.com'),
            alloc('4', 'b', person_name='Alexander Smith', person_email='alex@example.com'),
        ],
        today=TODAY,
    )[0]
    assert email_backed['relationship_type'] == 'shared_resource'
    assert email_backed['confidence'] > name_only['confidence']
    assert email_backed['confidence'] < 1
    assert all(r['person_email'] for r in email_backed['evidence_refs'])
    assert 'same email' in email_backed['description']


def test_different_resource_emails_do_not_link_even_when_names_match():
    rows = [
        alloc('1', 'a', person_name='Alex Smith', person_email='alex.one@example.com'),
        alloc('2', 'b', person_name='Alex Smith', person_email='alex.two@example.com'),
    ]
    assert infer_relationships([], rows, today=TODAY) == []


def test_email_backed_allocation_does_not_merge_with_name_only_allocation():
    rows = [
        alloc('1', 'a', person_name='Alex Smith', person_email='alex@example.com'),
        alloc('2', 'b', person_name='Alex Smith'),
    ]
    assert infer_relationships([], rows, today=TODAY) == []
