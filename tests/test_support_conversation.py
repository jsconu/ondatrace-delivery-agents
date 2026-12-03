"""Customer case conversations preserve authorization, retry receipts and response clocks."""
import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from pmo_agents import support_cases as support
from pmo_agents.config import settings
from pmo_agents.mcp_server import build_server

NOW=datetime(2026,11,6,12,tzinfo=timezone.utc)


def case(conn,org,user,**kwargs):
    return support.create_case(conn,org,user,'Fictional support issue','Original product description.',str(uuid4()),now=NOW,**kwargs)


def colleague(conn,org,operator=False):
    user=str(conn.execute("INSERT INTO users(email,password_hash,is_operator) VALUES (%s,'x',%s) RETURNING id",
        (str(uuid4())+'@example.com',operator)).fetchone()['id'])
    conn.execute('INSERT INTO user_orgs(org_id,user_id) VALUES (%s,%s)',(org,user))
    return user


def test_conversation_pages_are_bounded_stable_and_hide_operator_references(pg_conn,org_id,member_id):
    c=case(pg_conn,org_id,member_id)
    for index in range(25):
        support.add_detail(pg_conn,org_id,member_id,c['id'],f'Detail {index}',str(uuid4()),now=NOW+timedelta(minutes=1))
    op=colleague(pg_conn,org_id,True)
    support.record_human_response(pg_conn,str(c['id']),op,'A human checked this product issue.','internal-delivery-test-ref',
        NOW+timedelta(minutes=2),NOW+timedelta(hours=2),str(uuid4()),now=NOW+timedelta(minutes=3))
    initial={str(r['id']) for r in pg_conn.execute('SELECT id FROM support_case_events WHERE case_id=%s',(c['id'],)).fetchall()}
    page=support.get_conversation(pg_conn,org_id,member_id,c['id'],limit=7)
    assert len(page['events'])==7 and page['newest_first'] and page['next_before_event_id']
    assert 'internal-delivery-test-ref' not in json.dumps(page,default=str)
    assert str(op) not in json.dumps(page,default=str)
    assert all('actor_id' not in e and 'delivery_reference' not in e and 'request_id' not in e for e in page['events'])
    assert 'description' not in page['case'] and 'reporter_id' not in page['case']
    assert page['web_path']==f'/support/cases/{org_id}/{c["id"]}'
    ids=[str(e['id']) for e in page['events']]
    newer=support.add_detail(pg_conn,org_id,member_id,c['id'],'Newer detail.',str(uuid4()),now=NOW+timedelta(minutes=4))
    while page['next_before_event_id']:
        page=support.get_conversation(pg_conn,org_id,member_id,c['id'],page['next_before_event_id'],limit=7)
        ids.extend(str(e['id']) for e in page['events'])
    assert set(ids)==initial and len(ids)==len(initial) and newer['event_id'] not in ids
    latest=support.get_conversation(pg_conn,org_id,member_id,c['id'])
    assert len(latest['events'])==20 and str(latest['events'][0]['id'])==newer['event_id']
    summaries=support.list_mine(pg_conn,member_id,org_id,summaries_only=True)
    assert 'description' not in summaries[0] and 'request_id' not in summaries[0]
    assert 'description' in support.list_mine(pg_conn,member_id,org_id)[0]  # Existing web contract.


def test_details_keep_pending_deadline_and_retries_do_not_reopen_a_replied_cycle(pg_conn,org_id,member_id):
    c=case(pg_conn,org_id,member_id)
    req=str(uuid4())
    saved=support.add_detail(pg_conn,org_id,member_id,c['id'],'More product details.',req,now=NOW+timedelta(minutes=1))
    assert support.get_mine(pg_conn,org_id,member_id,c['id'])['response_due_at']==c['response_due_at']
    op=colleague(pg_conn,org_id,True)
    support.record_human_response(pg_conn,str(c['id']),op,'A substantive response already sent.','test-delivery-ref',
        NOW+timedelta(minutes=2),NOW+timedelta(hours=2),str(uuid4()),now=NOW+timedelta(minutes=3))
    assert saved==support.add_detail(pg_conn,org_id,member_id,c['id'],'More product details.',req,now=NOW+timedelta(hours=1))
    assert support.get_mine(pg_conn,org_id,member_id,c['id'])['needs_reply_since'] is None
    support.add_detail(pg_conn,org_id,member_id,c['id'],'A new question after the reply.',str(uuid4()),now=NOW+timedelta(minutes=4))
    current=support.get_conversation(pg_conn,org_id,member_id,c['id'])['case']
    assert current['response_cycle']==2 and current['response_due_at']==NOW+timedelta(minutes=4,hours=24)
    assert current['first_response_due_at']==c['first_response_due_at'] and current['first_human_response_at']==NOW+timedelta(minutes=2)
    with pytest.raises(ValueError,match='already used'):
        support.add_detail(pg_conn,org_id,member_id,c['id'],'Changed retry text.',req,now=NOW+timedelta(minutes=5))


def test_reply_request_cannot_alias_the_case_creation_event(pg_conn,org_id,member_id):
    c=case(pg_conn,org_id,member_id)
    with pytest.raises(ValueError,match='already used'):
        support.add_detail(pg_conn,org_id,member_id,c['id'],c['description'],c['request_id'],now=NOW)
    assert len(support.events(pg_conn,c['id']))==1


def test_reporter_membership_org_and_page_cursors_are_rechecked(pg_conn,org_id,member_id):
    c=case(pg_conn,org_id,member_id)
    other=colleague(pg_conn,org_id)
    pg_conn.execute('UPDATE user_orgs SET is_owner=true WHERE org_id=%s AND user_id=%s',(org_id,other))
    other_case=case(pg_conn,org_id,other)
    cursor=str(support.events(pg_conn,other_case['id'])[0]['id'])
    with pytest.raises(ValueError,match='page is unavailable'):
        support.get_conversation(pg_conn,org_id,member_id,c['id'],cursor)
    for org,user in [(org_id,other),(str(uuid4()),member_id)]:
        with pytest.raises(PermissionError,match='Case not found'):
            support.get_conversation(pg_conn,org,user,c['id'])
        with pytest.raises(PermissionError,match='Case not found'):
            support.add_detail(pg_conn,org,user,c['id'],'Must not be saved.',str(uuid4()))
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s',(org_id,member_id))
    with pytest.raises(PermissionError,match='Case not found'):
        support.get_conversation(pg_conn,org_id,member_id,c['id'])
    with pytest.raises(PermissionError,match='Case not found'):
        support.add_detail(pg_conn,org_id,member_id,c['id'],'Must not be saved.',str(uuid4()))


@pytest.mark.parametrize('limit',[0,21,True])
def test_conversation_limit_cannot_expand_the_payload(pg_conn,org_id,member_id,limit):
    c=case(pg_conn,org_id,member_id)
    with pytest.raises(ValueError,match='1–20'):
        support.get_conversation(pg_conn,org_id,member_id,c['id'],limit=limit)


def test_mcp_read_scope_and_context_guards_enforce_case_access(pg_conn,org_id,member_id,monkeypatch):
    monkeypatch.setattr(settings,'server_ai_enabled',False)
    c=case(pg_conn,org_id,member_id)
    def call(app,name,args):
        return json.loads(asyncio.run(app.call_tool(name,args)).content[0].text)
    read=build_server(connect=lambda:nullcontext(pg_conn),identity=lambda:(org_id,member_id,frozenset({'read'})))
    assert call(read,'get_support_case',{'case_id':str(c['id'])})['case']['id']==str(c['id'])
    args={'case_id':str(c['id']),'body':'More product details.','request_id':str(uuid4())}
    assert 'error' in call(read,'add_support_case_detail',args)
    app=build_server(org_id,member_id,connect=lambda:nullcontext(pg_conn))
    for key in ('expected_org_id','expected_user_id'):
        assert 'changed' in call(app,'add_support_case_detail',{**args,key:str(uuid4())})['error']
    assert len(support.events(pg_conn,c['id']))==1
    saved=call(app,'add_support_case_detail',{**args,'expected_org_id':org_id,'expected_user_id':member_id})
    assert saved['saved'] and saved==call(app,'add_support_case_detail',args)
    assert len(support.events(pg_conn,c['id']))==2
    assert call(app,'get_my_support_cases',{})[0]['id']==str(c['id'])
    assert 'description' not in call(app,'get_my_support_cases',{})[0]


def test_same_detail_request_is_deduplicated_across_database_sessions():
    from concurrent.futures import ThreadPoolExecutor,TimeoutError
    from threading import Event
    import psycopg
    from psycopg.rows import dict_row
    org,user=None,None
    with psycopg.connect(settings.test_database_url,row_factory=dict_row) as a:
        try:
            org=str(a.execute("INSERT INTO orgs(name) VALUES ('Conversation concurrency') RETURNING id").fetchone()['id'])
            user=colleague(a,org)
            c=case(a,org,user)
            a.commit()
            a.execute("SET LOCAL lock_timeout='5s'")
            req=str(uuid4())
            first=support.add_detail(a,org,user,c['id'],'Concurrent retry.',req,now=NOW+timedelta(minutes=1))
            started=Event()
            def retry():
                with psycopg.connect(settings.test_database_url,row_factory=dict_row) as b:
                    b.execute("SET LOCAL lock_timeout='5s'")
                    started.set()
                    return support.add_detail(b,org,user,c['id'],'Concurrent retry.',req,now=NOW+timedelta(minutes=2))
            with ThreadPoolExecutor(max_workers=1) as executor:
                future=executor.submit(retry)
                assert started.wait(2)
                try:
                    with pytest.raises(TimeoutError): future.result(timeout=.1)
                finally:
                    a.commit()
                assert future.result(timeout=5)==first
            assert len(support.events(a,c['id']))==2
            assert support.get_mine(a,org,user,c['id'])['response_due_at']==c['response_due_at']
        finally:
            a.rollback()
            if org: a.execute('DELETE FROM orgs WHERE id=%s',(org,))
            if user: a.execute('DELETE FROM users WHERE id=%s',(user,))
            a.commit()
