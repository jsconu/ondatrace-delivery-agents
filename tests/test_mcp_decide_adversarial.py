"""Independent acceptance probes for Claude's in-card decision work; no production data."""
import pytest
import asyncio
import json

from pmo_agents.config import settings
from tests.test_mcp_decide import _proposal, _status, call, server_for  # noqa: F401


@pytest.fixture(autouse=True)
def allow_decisions(monkeypatch):
    monkeypatch.setattr(settings, 'mcp_decide_enabled', True)


@pytest.mark.parametrize('missing', ['expected_org_id', 'expected_user_id', 'both'])
def test_decision_requires_the_identity_the_person_saw(server_for, pg_conn, org_id, member_id, missing):
    _, proposal = _proposal(pg_conn, org_id, member_id)
    args = {'proposal_id':proposal, 'decision':'accept', 'expected_org_id':org_id, 'expected_user_id':member_id}
    for key in ('expected_org_id', 'expected_user_id'):
        if missing in (key, 'both'):
            args.pop(key)
    server = server_for(org_id, member_id)
    response = asyncio.run(server.call_tool('decide_proposal', args))
    result = json.loads(response.content[0].text)
    assert 'error' in result, 'An irreversible card action must fail closed when its displayed identity is missing.'
    assert _status(pg_conn, proposal) == 'open'


def test_changed_underlying_value_cannot_be_approved_from_an_old_card(server_for, pg_conn, org_id, member_id):
    project, proposal = _proposal(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-02-01' WHERE id=%s", (project,))
    result = call(server_for(org_id, member_id), 'decide_proposal', {'proposal_id':proposal, 'decision':'accept',
        'expected_org_id':org_id, 'expected_user_id':member_id})
    assert 'error' in result and _status(pg_conn, proposal) == 'open'
    assert str(pg_conn.execute('SELECT target_completion_date FROM projects WHERE id=%s', (project,)).fetchone()['target_completion_date']) == '2027-02-01'


def test_competing_second_decision_does_not_change_the_first(server_for, pg_conn, org_id, member_id):
    _, proposal = _proposal(pg_conn, org_id, member_id)
    server = server_for(org_id, member_id)
    args = {'proposal_id':proposal, 'expected_org_id':org_id, 'expected_user_id':member_id}
    first = call(server, 'decide_proposal', {**args, 'decision':'reject'})
    second = call(server, 'decide_proposal', {**args, 'decision':'accept'})
    assert first['status'] == 'rejected' and ('error' in second or second.get('duplicate'))
    assert _status(pg_conn, proposal) == 'rejected'
