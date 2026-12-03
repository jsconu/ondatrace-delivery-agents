import asyncio
import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
import pytest

from pmo_agents import assistant_triage as triage, portfolio_reviews as reviews, source_access
from pmo_agents.config import settings
from pmo_agents.meeting_agent import tools as meetings
from pmo_agents.mcp_server import build_server

NOW = datetime.now(timezone.utc)


@pytest.fixture
def lead(pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings,'server_ai_enabled',False)
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=true WHERE org_id=%s AND user_id=%s',(org_id,member_id))
    pg_conn.execute('UPDATE orgs SET meeting_analysis_enabled=true WHERE id=%s',(org_id,))
    return member_id


def colleague(conn,org):
    user = str(conn.execute("INSERT INTO users(email,password_hash) VALUES (%s,'x') RETURNING id",(str(uuid4())+'@example.com',)).fetchone()['id'])
    conn.execute('INSERT INTO user_orgs(org_id,user_id,can_access_portfolio) VALUES (%s,%s,true)',(org,user))
    return user


def stage(conn,org,body='Testing moves to May 15.',owner=None,source='manual'):
    return meetings.stage_meeting(conn,org,source,'Fictional steering meeting',body,owner_user_id=owner)


def claim(conn,org,user,**kwargs):
    return triage.claim(conn,org,user,kwargs.pop('request_id',str(uuid4())),kwargs.pop('limit',1),'meeting',now=kwargs.pop('now',NOW),**kwargs)


def first(conn,org,user,**kwargs):
    return claim(conn,org,user,**kwargs)['items'][0]


def submit(conn,org,user,item,**kwargs):
    return triage.submit(conn,org,user,item['lease_id'],kwargs.pop('request_id',str(uuid4())),item['source_revision'],
        kwargs.pop('outcome','no_supported_change'),kwargs.pop('reason','No supported field change after reviewing the full transcript.'),
        now=kwargs.pop('now',NOW),**kwargs)


def proposal(conn,org):
    pid = str(conn.execute("INSERT INTO projects(org_id,project_name,status,target_completion_date) VALUES (%s,'Launch','finalized','2027-05-01') RETURNING id",(org,)).fetchone()['id'])
    return {'project_id':pid,'field':'target_completion_date','current_value':'2027-05-01',
            'new_value':'2027-05-15','reason':'Review the vendor testing window.','quote':'Testing moves to May 15.'}


def test_complete_meeting_discards_raw_text_but_preserves_citations_retry_and_review(pg_conn,org_id,lead):
    mid = stage(pg_conn,org_id)
    request = str(uuid4())
    batch = claim(pg_conn,org_id,lead,request_id=request)
    item,p = batch['items'][0],proposal(pg_conn,org_id)
    assert item['meeting_id']==mid and item['source_kind']=='meeting' and 'message_id' not in item
    req = str(uuid4())
    saved = submit(pg_conn,org_id,lead,item,request_id=req,outcome='proposals',proposals=[p])
    assert saved['transcript_discarded'] and len(saved['proposal_ids'])==1
    record = meetings.fetch_meeting(pg_conn,org_id,mid)
    assert record['transcript_text'] is None and record['status']=='processed'
    assert record['transcript_body_hash']==hashlib.sha256(p['quote'].encode()).hexdigest()
    assert saved==submit(pg_conn,org_id,lead,item,request_id=req,outcome='proposals',proposals=[p],now=NOW+timedelta(days=1))
    receipt = claim(pg_conn,org_id,lead,request_id=request)['items'][0]
    assert receipt['submitted'] and receipt['quoted_source_data'] is None and receipt['result']==saved
    with pytest.raises(ValueError,match='discarded'):
        triage.read_chunk(pg_conn,org_id,lead,item['lease_id'],item['source_revision'],0,now=NOW)
    row = pg_conn.execute('SELECT evidence_refs,status FROM state_change_proposals WHERE id=%s',(saved['proposal_ids'][0],)).fetchone()
    assert row['status']=='open' and row['evidence_refs'][0]['meeting_id']==mid
    assert source_access.can_read_evidence_refs(pg_conn,org_id,lead,row['evidence_refs'])
    other = colleague(pg_conn,org_id)
    app = build_server(org_id,other,connect=lambda:nullcontext(pg_conn))
    result = json.loads(asyncio.run(app.call_tool('get_attention_item',{'item_type':'proposal','item_id':saved['proposal_ids'][0]})).content[0].text)
    assert 'error' not in result and p['quote'] in json.dumps(result)
    draft = reviews.prepare(pg_conn,org_id,lead,str(uuid4()),NOW.date().isoformat(),NOW.date().isoformat(),now=NOW)
    published = reviews.publish(pg_conn,org_id,lead,draft['id'],draft['snapshot_hash'],str(uuid4()),confirmed=True,now=NOW)
    assert reviews.get(pg_conn,org_id,other,published['id'])['snapshot']['attention']
    pg_conn.execute("UPDATE meeting_records SET title='Corrected title' WHERE id=%s",(mid,))
    assert not source_access.can_read_evidence_refs(pg_conn,org_id,lead,row['evidence_refs'])
    assert reviews.get(pg_conn,org_id,other,published['id'])['snapshot']['attention']==[]


def test_long_meeting_and_invalid_proposal_never_discard_incomplete_work(pg_conn,org_id,lead):
    mid = stage(pg_conn,org_id,'😀'*24000+'Testing moves to May 15.')
    item,p = first(pg_conn,org_id,lead),proposal(pg_conn,org_id)
    assert item['chunk']['count']==3
    with pytest.raises(ValueError,match='Fetch every'):
        submit(pg_conn,org_id,lead,item)
    for index in (2,1):
        triage.read_chunk(pg_conn,org_id,lead,item['lease_id'],item['source_revision'],index,now=NOW)
    with pytest.raises(ValueError,match='quote'):
        submit(pg_conn,org_id,lead,item,outcome='proposals',proposals=[{**p,'quote':'Invented evidence'}])
    assert meetings.fetch_meeting(pg_conn,org_id,mid)['transcript_text'] is not None
    with pytest.raises(ValueError,match='Reconcile'):
        submit(pg_conn,org_id,lead,item,outcome='proposals',proposals=[p,p])
    submit(pg_conn,org_id,lead,item,outcome='proposals',proposals=[p])
    assert meetings.fetch_meeting(pg_conn,org_id,mid)['transcript_text'] is None
    info = triage.status(pg_conn,org_id,lead,now=NOW)
    assert info['pending']==0 and info['by_source_kind']['meeting']['last_completed_at']==NOW


def test_consent_and_server_ai_gate_leave_transcripts_untouched(pg_conn,org_id,lead,monkeypatch):
    mid = stage(pg_conn,org_id)
    monkeypatch.setattr(settings,'server_ai_enabled',True)
    assert triage.status(pg_conn,org_id,lead,now=NOW)['by_source_kind']['meeting']['claim_available'] is False
    with pytest.raises(ValueError,match='SERVER_AI_ENABLED=false'):
        claim(pg_conn,org_id,lead)
    monkeypatch.setattr(settings,'server_ai_enabled',False)
    item = first(pg_conn,org_id,lead)
    meetings.set_meeting_analysis_enabled(pg_conn,org_id,False)
    assert meetings.fetch_meeting(pg_conn,org_id,mid)['transcript_text'] is None
    assert triage.status(pg_conn,org_id,lead,now=NOW)['pending']==0
    with pytest.raises(PermissionError,match='Owner'):
        submit(pg_conn,org_id,lead,item)


@pytest.mark.parametrize('change',['body','title','attendees','project','owner','url'])
def test_meeting_source_edits_invalidate_an_active_claim(pg_conn,org_id,lead,change):
    mid = stage(pg_conn,org_id,'x'*13000)
    item = first(pg_conn,org_id,lead)
    if change=='body':
        pg_conn.execute("UPDATE meeting_records SET transcript_text=transcript_text||' edited' WHERE id=%s",(mid,))
    elif change=='title':
        pg_conn.execute("UPDATE meeting_records SET title='New identity' WHERE id=%s",(mid,))
    elif change=='attendees':
        pg_conn.execute("UPDATE meeting_records SET attendees='[{\"name\":\"New attendee\"}]'::jsonb WHERE id=%s",(mid,))
    elif change=='project':
        p = proposal(pg_conn,org_id)
        pg_conn.execute('UPDATE meeting_records SET project_id=%s WHERE id=%s',(p['project_id'],mid))
    elif change=='owner':
        pg_conn.execute('UPDATE meeting_records SET owner_user_id=%s WHERE id=%s',(colleague(pg_conn,org_id),mid))
    else:
        pg_conn.execute("UPDATE meeting_records SET source_url='https://example.com/changed' WHERE id=%s",(mid,))
    with pytest.raises(ValueError,match='changed|unavailable'):
        triage.read_chunk(pg_conn,org_id,lead,item['lease_id'],item['source_revision'],1,now=NOW)
    assert meetings.fetch_meeting(pg_conn,org_id,mid)['transcript_text'] is not None


def test_counts_claims_and_personal_source_deletion_fail_closed(pg_conn,org_id,lead):
    owner = colleague(pg_conn,org_id)
    personal = stage(pg_conn,org_id,owner=owner,source='teams')
    stage(pg_conn,org_id,'x'*(triage.MAX_SOURCE+1))
    stage(pg_conn,org_id,'x'*13000,source='upload')
    stage(pg_conn,org_id,source='teams')  # Ambiguous unowned legacy import is excluded from the new reader.
    info = triage.status(pg_conn,org_id,lead,now=NOW)
    assert info['pending']==2 and info['oversized']==1 and info['chunked']==1
    assert claim(pg_conn,org_id,lead,limit=5)['items'][0]['quoted_source_data']['source']=='upload'
    assert first(pg_conn,org_id,owner)['meeting_id']==personal
    pg_conn.execute('DELETE FROM users WHERE id=%s',(owner,))
    record = meetings.fetch_meeting(pg_conn,org_id,personal)
    assert record['owner_user_id'] is None and record['is_personal'] is True
    assert source_access.meeting_readers(pg_conn,org_id,[personal])[personal]==frozenset()
    assert all(i['meeting_id']!=personal for i in claim(pg_conn,org_id,lead,limit=5,now=NOW+timedelta(minutes=16))['items'])


def test_reclaim_resets_coverage_and_kind_is_bound_to_request(pg_conn,org_id,lead):
    stage(pg_conn,org_id,'x'*13000)
    request = str(uuid4())
    old = first(pg_conn,org_id,lead,request_id=request)
    with pytest.raises(ValueError,match='source kind'):
        triage.claim(pg_conn,org_id,lead,request,1,'inbox',now=NOW)
    triage.read_chunk(pg_conn,org_id,lead,old['lease_id'],old['source_revision'],1,now=NOW)
    other = colleague(pg_conn,org_id)
    assert claim(pg_conn,org_id,other)['items']==[]
    new = first(pg_conn,org_id,other,now=NOW+timedelta(minutes=16))
    assert new['delivered_chunks']==[0] and new['lease_id']!=old['lease_id']
    with pytest.raises(ValueError,match='unavailable'):
        submit(pg_conn,org_id,lead,old)
    with pytest.raises(ValueError,match='Fetch every'):
        submit(pg_conn,org_id,other,new,now=NOW+timedelta(minutes=16))


def test_meeting_mcp_read_scope_and_portfolio_access_are_required(pg_conn,org_id,lead):
    stage(pg_conn,org_id)
    item = first(pg_conn,org_id,lead)
    app = build_server(connect=lambda:nullcontext(pg_conn),identity=lambda:(org_id,lead,frozenset({'read'})))
    for name,args in [('claim_triage_updates',{'request_id':str(uuid4()),'source_kind':'meeting'}),
                     ('read_triage_chunk',{'lease_id':item['lease_id'],'source_revision':item['source_revision'],'chunk_index':0})]:
        assert 'error' in json.loads(asyncio.run(app.call_tool(name,args)).content[0].text)
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false,is_owner=false WHERE org_id=%s AND user_id=%s',(org_id,lead))
    with pytest.raises(PermissionError,match='Portfolio'):
        submit(pg_conn,org_id,lead,item)


def test_concurrent_meeting_claims_skip_uncommitted_source():
    from psycopg.rows import dict_row
    org,user1,user2=None,None,None
    # Only this test commits fixtures; isolated connections prove SKIP LOCKED under real overlap.
    with psycopg.connect(settings.test_database_url,row_factory=dict_row) as a, psycopg.connect(settings.test_database_url,row_factory=dict_row) as b:
        try:
            org=str(a.execute("INSERT INTO orgs(name,meeting_analysis_enabled) VALUES ('Meeting concurrency',true) RETURNING id").fetchone()['id'])
            user1,user2=colleague(a,org),colleague(a,org)
            stage(a,org)
            a.commit()
            a.execute("SET LOCAL lock_timeout='2s'")
            b.execute("SET LOCAL lock_timeout='2s'")
            # No provider or model is used by the domain claim.
            from pmo_agents import meeting_triage
            original=settings.server_ai_enabled
            settings.server_ai_enabled=False
            try:
                assert len(meeting_triage.claim(a,org,user1,str(uuid4()),1,now=NOW)['items'])==1
                assert meeting_triage.claim(b,org,user2,str(uuid4()),1,now=NOW)['items']==[]
            finally:
                settings.server_ai_enabled=original
        finally:
            a.rollback(); b.rollback()
            if org: a.execute('DELETE FROM orgs WHERE id=%s',(org,))
            for user in (user1,user2):
                if user: a.execute('DELETE FROM users WHERE id=%s',(user,))
            a.commit()


def test_meeting_chunk_matches_the_published_decoded_contract(pg_conn, org_id, lead):
    from jsonschema import Draft202012Validator, ValidationError
    from pmo_agents.mcp_payloads import decoded_schema
    stage(pg_conn, org_id)
    item = first(pg_conn, org_id, lead)
    body = triage.read_chunk(pg_conn, org_id, lead, item['lease_id'], item['source_revision'], 0, now=NOW)
    # Match the MCP JSON encoder's datetime conversion.
    payload = json.loads(json.dumps(body, default=str))
    validator = Draft202012Validator(decoded_schema('read_triage_chunk'))
    validator.validate(payload)
    payload.pop('meeting_id')
    with pytest.raises(ValidationError):
        validator.validate(payload)
