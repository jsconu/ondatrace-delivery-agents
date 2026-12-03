from uuid import uuid4

import pytest

from pmo_agents import pilot_measurements as pm
from pmo_agents.decisions import create_decision


def test_pilot_feedback_preserves_unknowns_and_pending(pg_conn,org_id,member_id):
    did=create_decision(pg_conn,org_id=org_id,decision_text='Try new sequence')
    pm.record(pg_conn,org_id,member_id,'decision',did,str(uuid4()),'useful')
    report=pm.summary(pg_conn,org_id)
    assert report['reviewed_person_item_pairs']==1
    assert report['median_review_seconds'] is None
    assert report['reported_follow_through']['pending']==1
    assert report['verified_business_value'] is None


def test_retries_do_not_duplicate_and_updated_feedback_does_not_inflate_denominator(pg_conn,org_id,member_id):
    did=create_decision(pg_conn,org_id=org_id,decision_text='Decision')
    request=str(uuid4())
    for _ in range(2):pm.record(pg_conn,org_id,member_id,'decision',did,request,'uncertain',120)
    pm.record(pg_conn,org_id,member_id,'decision',did,str(uuid4()),'useful',30,'helped')
    assert pg_conn.execute('SELECT count(*) AS n FROM pilot_review_measurements').fetchone()['n']==2
    report=pm.summary(pg_conn,org_id)
    assert report['reviewed_person_item_pairs']==1 and report['median_review_seconds']==30
    assert report['assessments']['useful']==1
    assert report['reported_follow_through']['helped']==1


def test_nonmember_or_hidden_item_cannot_be_measured(pg_conn,org_id,member_id):
    other=str(pg_conn.execute("INSERT INTO orgs(name,is_pilot) VALUES('Other',true) RETURNING id").fetchone()['id'])
    did=create_decision(pg_conn,org_id=other,decision_text='Private')
    with pytest.raises(PermissionError):pm.record(pg_conn,org_id,member_id,'decision',did,str(uuid4()),'useful')
    with pytest.raises(PermissionError):pm.record(pg_conn,other,member_id,'decision',did,str(uuid4()),'useful')
    assert pm.summary(pg_conn,org_id)['reviewed_person_item_pairs']==0


@pytest.mark.parametrize('seconds',[-1,True,86401,1.5])
def test_invalid_measurement_rejected(pg_conn,org_id,member_id,seconds):
    with pytest.raises(ValueError):pm.record(pg_conn,org_id,member_id,'decision',str(uuid4()),str(uuid4()),'useful',seconds)
