import json
from uuid import uuid4

import pytest

from pmo_agents import memory_workspace as workspace
from pmo_agents.fact_history import read_history
from tests.test_fact_history import _seed
from tests.test_portfolio_reasoning import _owner, _message, portfolio


def test_supported_correction_preserves_history_and_explicit_period(pg_conn,org_id,portfolio):
    owner = _owner(pg_conn,org_id)
    _,fid = _seed(pg_conn,org_id,portfolio[0])
    before = read_history(pg_conn,org_id,owner,fid)[-1]
    mid = _message(pg_conn,org_id,'The dependency is removed for the December release.')
    workspace.correct(pg_conn,org_id,owner,fid,before['revision_id'],'December release has no API dependency',mid,'Revised architecture',effective_from='2026-12-01',effective_until='2026-12-31')
    history = read_history(pg_conn,org_id,owner,fid)
    assert len(history)==2 and history[0]['statement']==before['statement']
    assert history[-1]['effective_from']=='2026-12-01' and history[-1]['correction_note']=='Revised architecture'
    with pytest.raises(ValueError):
        workspace.correct(pg_conn,org_id,owner,fid,before['revision_id'],'Stale correction',mid,'Old browser')


def test_shared_correction_cannot_use_private_or_other_tenant_evidence(pg_conn,org_id,portfolio,member_id):
    owner = _owner(pg_conn,org_id)
    _,fid = _seed(pg_conn,org_id,portfolio[0])
    revision = read_history(pg_conn,org_id,owner,fid)[-1]['revision_id']
    private = _message(pg_conn,org_id,'Private revised plan',owner=owner)
    with pytest.raises(ValueError):
        workspace.correct(pg_conn,org_id,owner,fid,revision,'Revised',private,'Personal source')
    with pytest.raises(ValueError):
        workspace.correct(pg_conn,org_id,owner,fid,revision,'Revised',str(uuid4()),'Missing source')
    assert workspace.visible_facts(pg_conn,org_id,owner)['items'][0]['revision_id']==revision


def test_coverage_and_paging_only_include_readable_sources(pg_conn,org_id,portfolio,member_id):
    owner = _owner(pg_conn,org_id)
    mid,fid = _seed(pg_conn,org_id,portfolio[0])
    assert workspace.coverage(pg_conn,org_id,owner)
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE org_id=%s", (org_id,))
    assert workspace.coverage(pg_conn,org_id,owner)==[]
    assert workspace.visible_facts(pg_conn,org_id,owner)['items']==[]


def test_invalid_effective_period_never_writes(pg_conn,org_id,portfolio):
    owner = _owner(pg_conn,org_id)
    mid,fid = _seed(pg_conn,org_id,portfolio[0])
    revision = read_history(pg_conn,org_id,owner,fid)[-1]['revision_id']
    with pytest.raises(ValueError):
        workspace.correct(pg_conn,org_id,owner,fid,revision,'Correction',mid,'Reason',effective_from='2027-02-01',effective_until='2027-01-01')
    assert len(read_history(pg_conn,org_id,owner,fid))==1
