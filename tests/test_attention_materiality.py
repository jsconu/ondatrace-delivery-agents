from datetime import datetime, timezone, timedelta
import json
import unittest
from pmo_agents.portfolio_intelligence.materiality import rank_items, score_item

NOW = datetime(2026, 9, 30, tzinfo=timezone.utc)


class MaterialityTests(unittest.TestCase):
    def test_urgent_decision_outranks_low_severity_finding(self):
        low = dict(id='low', kind='shared_risk', severity='low')
        urgent = dict(id='urgent', kind='proposed_change', severity='medium', detail_type='proposal',
                      proposal={'field_name': 'due_date', 'proposed_value': '2026-10-01'})
        ranked = rank_items([low, urgent], now=NOW)
        self.assertEqual(ranked[0]['id'], 'urgent')
        self.assertIn('Deadline within 1 days', ranked[0]['ranking']['reasons'])

    def test_critical_tier_survives_low_confidence_and_negative_feedback(self):
        critical = dict(id='critical', kind='shared_risk', severity='critical', confidence=.1)
        urgent = dict(id='urgent', kind='decision_needed', severity='high', decision_needed=True,
                      decision_deadline=NOW, project_ids=['1', '2', '3', '4'], confidence=1, first_observed_at=NOW)
        ranked = rank_items([urgent, critical], now=NOW, my_projects={'1'}, adjustments={'shared_risk': -400})
        self.assertEqual(ranked[0]['id'], 'critical')
        self.assertNotIn('feedback', critical['ranking']['components'])

    def test_customer_exposure_can_lift_medium_above_high_internal_work(self):
        customer = dict(id='customer', kind='shared_risk', severity='medium', customer_facing=True)
        internal = dict(id='internal', kind='shared_risk', severity='high')
        ranked = rank_items([internal, customer], now=NOW)
        self.assertEqual(ranked[0]['id'], 'customer')
        self.assertEqual(customer['ranking']['components']['customer_exposure'], 24)
        self.assertIn('Customer-facing work or risk is affected', customer['ranking']['reasons'])

    def test_unresolved_age_rises_gradually_and_is_capped(self):
        young = score_item(
            dict(kind='shared_risk', severity='medium', first_observed_at=NOW - timedelta(days=4)),
            now=NOW, my_projects=set(),
        )
        old = score_item(
            dict(kind='shared_risk', severity='medium', first_observed_at=NOW - timedelta(days=40)),
            now=NOW, my_projects=set(),
        )
        self.assertEqual(young['components']['unresolved_age'], 4)
        self.assertEqual(old['components']['unresolved_age'], 12)
        self.assertEqual(old['version'], 2)
        self.assertNotIn('novelty', old['components'])

    def test_refresh_does_not_manufacture_novelty_and_feedback_is_bounded(self):
        item = dict(kind='shared_risk', severity='medium', first_observed_at=NOW - timedelta(days=20), last_observed_at=NOW)
        score = score_item(item, now=NOW, my_projects=set(), adjustment=99)
        self.assertNotIn('novelty', score['components'])
        self.assertEqual(score['components']['feedback'], 4)
        self.assertEqual(score['score'], sum(score['components'].values()))


if __name__ == '__main__':
    unittest.main()



def test_customer_facing_register_evidence_changes_real_attention_order(pg_conn, org_id, member_id):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView

    project_id = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Client Launch', 'finalized') RETURNING id",
        (org_id,),
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO risk_register "
        "(project_id, risk_key, risk_description, category, severity, evidence, first_detected_date, "
        "still_open, customer_facing, lifecycle_status, last_observed_at) "
        "VALUES (%s, 'customer-risk', 'Client launch may slip', 'schedule', 'medium', '[]', CURRENT_DATE, "
        "true, true, 'active', now())",
        (project_id,),
    )
    customer_id = str(pg_conn.execute(
        "INSERT INTO portfolio_findings "
        "(org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs) "
        "VALUES (%s, 'shared_risk', 'medium', 'Customer launch', 'Customer impact', %s::jsonb, %s::jsonb) "
        "RETURNING id",
        (
            org_id, json.dumps([project_id]),
            json.dumps([{"kind": "risk", "project_id": project_id, "key": "customer-risk"}]),
        ),
    ).fetchone()["id"])
    internal_id = str(pg_conn.execute(
        "INSERT INTO portfolio_findings "
        "(org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs) "
        "VALUES (%s, 'shared_risk', 'high', 'Internal issue', 'Internal only', %s::jsonb, '[]'::jsonb) "
        "RETURNING id",
        (org_id, json.dumps([project_id])),
    ).fetchone()["id"])

    queue = AttentionView(pg_conn, org_id, member_id).queue(limit=2)

    assert [str(i["id"]) for i in queue] == [customer_id, internal_id]
    assert queue[0]["customer_facing"] is True
    assert queue[0]["ranking"]["components"]["customer_exposure"] == 24
