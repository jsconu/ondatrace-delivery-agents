"""Pure semantic boundaries; also runnable without the application's dependencies."""
import unittest

from pmo_agents.portfolio_intelligence.claims import compare_claims, normalize_claim


def claim(predicate, value, **kwargs):
    return dict(org_id='org', subject_type='project', subject_id='project', **normalize_claim(predicate, value, **kwargs))


class ClaimNormalizationTests(unittest.TestCase):
    def test_equivalent_dates_and_statuses_do_not_conflict(self):
        for a, b in [('target_date', 'target_completion_date'), ('customer_commitment_date', 'committed_delivery_date')]:
            self.assertEqual(normalize_claim(a, 'October 19, 2026'), normalize_claim(b, '2026-10-19'))
        self.assertIsNone(compare_claims(claim('status', 'completed'), claim('status', 'DONE')))
        self.assertIsNone(compare_claims(claim('status', 'in progress'), claim('status', 'in_progress')))

    def test_ambiguous_values_are_not_claims(self):
        for predicate, value in [('due_date', 'next Friday'), ('due_date', '10/11/26'), ('due_date', 'October 19'),
                                 ('due_date', '2026-02-30'), ('status', 'maybe done'), ('owner', None),
                                 ('owner', {}), ('status', True), ('unknown', 'anything')]:
            with self.subTest(predicate=predicate, value=value):
                self.assertIsNone(normalize_claim(predicate, value))

    def test_delivery_bound_is_compared_with_commitment_not_forecast(self):
        earliest = claim('earliest_delivery_date', '2026-10-20')
        self.assertEqual(compare_claims(earliest, claim('committed_delivery_date', '2026-10-19')), 'delivery_commitment')
        self.assertIsNone(compare_claims(earliest, claim('committed_delivery_date', '2026-10-20')))
        self.assertIsNone(compare_claims(earliest, claim('target_date', '2026-10-19')))
        self.assertEqual(compare_claims(claim('committed_delivery_date', '2026-10-19'), earliest), 'delivery_commitment')

    def test_controlled_operational_states_are_normalized_but_not_inferred(self):
        self.assertEqual(
            normalize_claim('approval_status', 'Awaiting approval')['normalized_value'], 'pending'
        )
        self.assertEqual(
            normalize_claim('readiness_status', 'ready to launch')['normalized_value'], 'ready'
        )
        self.assertEqual(
            normalize_claim('availability_status', 'OOO')['normalized_value'], 'unavailable'
        )
        self.assertEqual(normalize_claim('status', 'paused')['normalized_value'], 'on_hold')
        for predicate, value in [
            ('approval_status', 'probably approved'),
            ('readiness_status', 'almost ready'),
            ('availability_status', 'maybe available'),
        ]:
            self.assertIsNone(normalize_claim(predicate, value))
        self.assertEqual(
            compare_claims(
                claim('approval_status', 'approved'),
                claim('approval_status', 'pending approval'),
            ),
            'value',
        )
        self.assertEqual(
            compare_claims(
                claim('availability_status', 'available'),
                claim('availability_status', 'out of office'),
            ),
            'value',
        )

    def test_exact_identity_and_period_boundaries(self):
        a, b = claim('status', 'done'), claim('status', 'blocked')
        self.assertEqual(compare_claims(a, b), 'value')
        for key in ('org_id', 'subject_id', 'subject_type', 'comparison_scope'):
            self.assertIsNone(compare_claims(a, {**b, key: 'other'}))
            self.assertIsNone(compare_claims(a, {**b, key: None}))

    def test_resource_totals_require_an_explicit_matching_period(self):
        period = dict(period_start='2026-10-01', period_end='2026-10-07')
        required = claim('required_hours_per_week', '40.00', **period)
        self.assertEqual(required['normalized_value'], '40')
        self.assertEqual(normalize_claim('available_hours_per_week', '-0', **period),
                         normalize_claim('available_hours_per_week', '0', **period))
        self.assertEqual(compare_claims(required, claim('available_hours_per_week', '32', **period)), 'resource_capacity')
        self.assertIsNone(compare_claims(required, claim('available_hours_per_week', '40', **period)))
        for value in ('NaN', 'Infinity', '-1', '40 hours', '1000001'):
            self.assertIsNone(normalize_claim('required_hours_per_week', value, **period))
        self.assertIsNone(normalize_claim('available_hours_per_week', '40'))
        self.assertIsNone(normalize_claim('available_hours_per_week', '40', period_start='2026-10-07', period_end='2026-10-01'))

    def test_percent_complete_requires_explicit_percentage_and_as_of_date(self):
        period = dict(period_start='2026-10-02', period_end='2026-10-02')
        self.assertEqual(normalize_claim('percent_complete', '50%', **period)['normalized_value'], '50%')
        self.assertEqual(
            normalize_claim('percent_complete', '50.0 percent', **period)['normalized_value'], '50%'
        )
        self.assertEqual(
            normalize_claim('completion_percentage', '12.50%', **period)['normalized_value'],
            '12.5%',
        )
        self.assertEqual(
            normalize_claim('percent_complete', '50%', **period)['comparison_scope'],
            '2026-10-02/2026-10-02',
        )
        self.assertIsNone(normalize_claim('percent_complete', '50%'))
        self.assertIsNone(normalize_claim(
            'percent_complete', '50%', period_start='2026-10-01', period_end='2026-10-02'
        ))
        self.assertIsNone(normalize_claim('percent_complete', '50', **period))
        self.assertIsNone(normalize_claim('percent_complete', 'mostly done', **period))
        self.assertIsNone(normalize_claim('percent_complete', '101%', **period))
        self.assertIsNone(normalize_claim('percent_complete', '-1%', **period))

    def test_budget_constraint_requires_explicit_comparable_currency(self):
        estimate = claim('budget_estimate', '$525k')
        approved = claim('approved_budget', 'USD 500,000')
        self.assertEqual(estimate['normalized_value'], 'USD 525,000')
        self.assertEqual(approved['normalized_value'], 'USD 500,000')
        self.assertEqual(compare_claims(estimate, approved), 'budget_constraint')
        self.assertIsNone(compare_claims(claim('budget_estimate', '$500k'), approved))
        self.assertIsNone(compare_claims(claim('budget_estimate', 'EUR 525,000'), approved))
        self.assertIsNone(compare_claims(claim('budget_estimate', 'about $525k'), approved))
        self.assertIsNone(normalize_claim('approved_budget', 'about $500k'))
        self.assertEqual(
            normalize_claim('budget_limit', '$500k'),
            normalize_claim('approved_budget', 'USD 500,000'),
        )

    def test_authority_and_confidence_never_choose_a_winner(self):
        a, b = claim('status', 'done'), claim('status', 'blocked')
        a.update(confidence=1, authority_metadata={'actor_role': 'CEO'})
        b.update(confidence=.2, authority_metadata={'actor_role': 'engineer'})
        self.assertEqual(compare_claims(a, b), 'value')


if __name__ == '__main__':
    unittest.main()
