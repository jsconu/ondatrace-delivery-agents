"""A follow-through request must distinguish evidence from completion."""
import json
import re

import pytest

from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.portfolio_intelligence.follow_through_reading import plain
from tests.test_decision_diffusion import approved_change


@pytest.mark.parametrize('observed,headline,reason,action', [
    ('2026-10-01', 'API-1 · Oct 1, 2026 in Jira · Awaiting confirmation', f"still shows {plain('2026-10-01')}", 'which date to use'),
    ('2026-10-20', 'The date already matches', 'Nothing here shows whether the work itself is done', 'Keep the date'),
    (None, 'Check the missing date', 'has no date', 'Refresh'),
])
def test_guidance_changes_with_observation_without_closing_review(pg_conn, org_id, observed, headline, reason, action):
    _, _, task_id, _, _ = approved_change(pg_conn, org_id, confirm=False)
    before = pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()
    values = {} if observed is None else {'due_date': observed}
    pg_conn.execute('UPDATE task_sources SET observed_values = %s::jsonb WHERE task_id = %s',
                    (json.dumps(values), task_id))
    refresh_decision_impacts(pg_conn, org_id)
    finding = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()
    assert finding['id'] == before['id']
    assert finding['status'] == 'open'
    assert finding['headline'].startswith(headline)
    assert reason in finding['explanation'] and plain('2026-10-20') in finding['explanation']
    assert action in finding['suggested_action']
    assert 'due_date' not in finding['headline']
    # Dates are said the way a person says them everywhere a person reads them.
    for text in (finding['headline'], finding['explanation'], finding['suggested_action']):
        assert not re.search(r'\d{4}-\d{2}-\d{2}', text)
