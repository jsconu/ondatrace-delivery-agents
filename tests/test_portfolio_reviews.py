import asyncio
import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
import pytest

from pmo_agents import portfolio_reviews as reviews
from pmo_agents.config import settings
from pmo_agents.decisions import create_decision
from pmo_agents.mcp_server import build_server
from pmo_agents.state_change_proposals import create_state_change_proposal

NOW = datetime.now(timezone.utc)
START = (NOW.date()-timedelta(days=1)).isoformat()
END = (NOW.date()+timedelta(days=1)).isoformat()


@pytest.fixture
def lead(pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings,"server_ai_enabled",False)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=true WHERE org_id=%s AND user_id=%s", (org_id,member_id))
    return member_id


def project(conn, org):
    return str(conn.execute("INSERT INTO projects(org_id,project_name,status,target_completion_date) "
        "VALUES (%s,'Vendor launch','finalized','2027-05-01') RETURNING id", (org,)).fetchone()["id"])


def colleague(conn, org):
    user = str(conn.execute("INSERT INTO users(email,password_hash) VALUES (%s,'x') RETURNING id",
        (str(uuid4())+"@example.com",)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs(org_id,user_id,can_access_portfolio) VALUES (%s,%s,true)",(org,user))
    return user


def evidence(conn,org,pid,*,owner=None,text="Shared testing evidence suggests May 15."):
    mid = str(conn.execute("INSERT INTO inbox_messages(org_id,source,body,is_personal,owner_user_id) "
        "VALUES (%s,'chat',%s,%s,%s) RETURNING id", (org,text,owner is not None,owner)).fetchone()["id"])
    refs = [{"inbox_message_id":mid,"source_body_hash":hashlib.sha256(text.encode()).hexdigest(),"excerpt":text}]
    proposal = create_state_change_proposal(conn,org_id=org,project_id=pid,target_type="project",target_id=pid,
        field_name="target_completion_date",current_value="2027-05-01",proposed_value="2027-05-15",
        rationale="Testing needs a later date.",inbox_message_id=mid,evidence_refs=refs)
    return mid,proposal,refs


def prepare(conn,org,user,**kwargs):
    return reviews.prepare(conn,org,user,kwargs.pop("request_id",str(uuid4())),START,END,now=kwargs.pop("now",NOW),**kwargs)


def publish(conn,org,user,review,**kwargs):
    return reviews.publish(conn,org,user,str(review["id"]),kwargs.pop("snapshot_hash",review["snapshot_hash"]),
        kwargs.pop("request_id",str(uuid4())),confirmed=kwargs.pop("confirmed",True),now=kwargs.pop("now",NOW+timedelta(minutes=1)),**kwargs)


def test_same_frozen_id_reopens_in_another_members_fresh_session(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    mid,proposal,refs = evidence(pg_conn,org_id,pid)
    create_decision(pg_conn,org_id=org_id,project_id=pid,decision_text="Testing review assigned",actor="Priya",
                    rationale="Confirm the vendor window.",evidence_refs=refs)
    pg_conn.execute("INSERT INTO follow_up_reviews(org_id,project_id,entity_type,entity_id,review_at,reason,created_by,"
        "evidence_refs,requested_by_user_id,assigned_to_user_id,coordination_state,context_project_ids) "
        "VALUES (%s,%s,'proposal',%s,%s,'Confirm vendor testing',%s,%s::jsonb,%s,%s,'assigned',%s::jsonb)",
        (org_id,pid,proposal,NOW+timedelta(days=2),lead,json.dumps(refs),lead,lead,json.dumps([pid])))
    saved = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    second = colleague(pg_conn,org_id)
    server = build_server(org_id,second,connect=lambda:nullcontext(pg_conn))
    result = asyncio.run(server.call_tool("get_portfolio_review",{"review_id":str(saved["id"])}))
    reopened = json.loads(result.content[0].text)
    assert str(saved["id"]) in reopened["web_path"]
    assert reopened["snapshot"] == saved["snapshot"]
    assert reopened["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-01"
    assert reopened["snapshot"]["decisions"][0]["actor"] == "Priya"
    assert reopened["snapshot"]["followups"][0]["owner"] == "member@example.com"
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s",(pid,))
    pg_conn.execute("UPDATE follow_up_reviews SET coordination_state='completed',status='completed' WHERE org_id=%s",(org_id,))
    historical = reviews.get(pg_conn,org_id,second,str(saved["id"]))
    assert historical["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-01"
    assert historical["snapshot"]["followups"][0]["state"] == "assigned"
    assert historical["snapshot_hash"] == saved["snapshot_hash"]


def test_prepare_retry_does_not_rebuild_or_make_another_revision(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    key = str(uuid4())
    first = prepare(pg_conn,org_id,lead,request_id=key)
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s",(pid,))
    retry = prepare(pg_conn,org_id,lead,request_id=key,now=NOW+timedelta(hours=1))
    assert retry == first
    with pytest.raises(ValueError,match="different review"):
        prepare(pg_conn,org_id,lead,request_id=key,title="Different title")
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_review_revisions WHERE org_id=%s",(org_id,)).fetchone()["n"] == 1


def test_private_sources_never_enter_shared_snapshot_or_displace_shared_items(pg_conn,org_id,lead):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    pid = project(pg_conn,org_id)
    _,public,_ = evidence(pg_conn,org_id,pid)
    _,private,refs = evidence(pg_conn,org_id,pid,owner=lead,text="Personal source never publish this detail.")
    pg_conn.execute("UPDATE state_change_proposals SET rationale='Personal narrative should stay private',"
                    "impact_time=%s::jsonb WHERE id=%s",(json.dumps({"critical":True}),private))
    queue = AttentionView.for_member(pg_conn,org_id,lead).shared_queue(1)
    assert [str(i["id"]) for i in queue] == [public]
    draft = prepare(pg_conn,org_id,lead)
    internal = pg_conn.execute("SELECT snapshot FROM portfolio_review_revisions WHERE id=%s",(draft["id"],)).fetchone()["snapshot"]
    assert "Personal narrative" not in json.dumps(internal)
    assert private not in json.dumps(internal)
    assert public in json.dumps(internal)
    for item in internal["attention"]:
        assert all("body" not in r and "excerpt" not in r for r in item["_evidence"]["refs"])


def test_drafts_are_preparer_only_and_read_scope_cannot_prepare(pg_conn,org_id,lead):
    project(pg_conn,org_id)
    draft = prepare(pg_conn,org_id,lead)
    other = colleague(pg_conn,org_id)
    assert reviews.list_reviews(pg_conn,org_id,other)["reviews"] == []
    with pytest.raises(ValueError,match="unavailable"):
        reviews.get(pg_conn,org_id,other,str(draft["id"]))
    app = build_server(connect=lambda:nullcontext(pg_conn),identity=lambda:(org_id,lead,frozenset({"read"})))
    result = asyncio.run(app.call_tool("prepare_portfolio_review",{
        "request_id":str(uuid4()),"period_start":START,"period_end":END}))
    assert "error" in json.loads(result.content[0].text)
    assert not any("publish" in t.name for t in asyncio.run(app.list_tools()))


@pytest.mark.parametrize("change",["project","source","proposal","restriction"])
def test_publication_rejects_material_changes_since_preview(pg_conn,org_id,lead,change):
    pid = project(pg_conn,org_id)
    mid,proposal,_ = evidence(pg_conn,org_id,pid)
    draft = prepare(pg_conn,org_id,lead)
    if change == "project":
        pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s",(pid,))
    elif change == "source":
        pg_conn.execute("UPDATE inbox_messages SET body='Edited source' WHERE id=%s",(mid,))
    elif change == "proposal":
        pg_conn.execute("UPDATE state_change_proposals SET status='rejected' WHERE id=%s",(proposal,))
    else:
        pg_conn.execute("UPDATE inbox_messages SET access_mode='restricted' WHERE id=%s",(mid,))
    with pytest.raises(ValueError,match="changed|unavailable"):
        publish(pg_conn,org_id,lead,draft)
    assert reviews.get(pg_conn,org_id,lead,str(draft["id"]))["status"] == "draft"


def test_source_revocation_filters_published_entries_and_all_text_exports(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    mid,_,_ = evidence(pg_conn,org_id,pid)
    published = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    other = colleague(pg_conn,org_id)
    pg_conn.execute("UPDATE inbox_messages SET access_mode='restricted' WHERE id=%s",(mid,))
    pg_conn.execute("INSERT INTO source_access_grants(org_id,message_id,user_id) VALUES (%s,%s,%s)",(org_id,mid,lead))
    mine = reviews.get(pg_conn,org_id,lead,str(published["id"]))
    theirs = reviews.get(pg_conn,org_id,other,str(published["id"]))
    assert mine["snapshot"]["attention"] and theirs["snapshot"]["attention"] == []
    assert "Testing needs a later date" not in reviews.as_text(theirs)
    assert "_evidence" not in json.dumps(theirs,default=str)
    assert "omitted_count" not in theirs and "total_attention" not in theirs
    pg_conn.execute("UPDATE inbox_messages SET source_state='deleted' WHERE id=%s",(mid,))
    assert reviews.get(pg_conn,org_id,lead,str(published["id"]))["snapshot"]["attention"] == []


def test_edited_source_hides_old_snapshot_without_rewriting_it(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    mid,_,_ = evidence(pg_conn,org_id,pid)
    published = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    pg_conn.execute("UPDATE inbox_messages SET body='Testing changed after publication.' WHERE id=%s",(mid,))
    reopened = reviews.get(pg_conn,org_id,lead,str(published["id"]))
    assert reopened["snapshot"]["attention"] == []
    raw = pg_conn.execute("SELECT snapshot,snapshot_hash FROM portfolio_review_revisions WHERE id=%s",(published["id"],)).fetchone()
    assert raw["snapshot"]["attention"] and raw["snapshot_hash"] == published["snapshot_hash"]


def test_task_source_reobservation_preserves_history_but_reassociation_cannot_widen_it(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    mid,proposal,_ = evidence(pg_conn,org_id,pid)
    task = pg_conn.execute("INSERT INTO tasks(project_id,title) VALUES (%s,'Vendor testing') RETURNING id",(pid,)).fetchone()["id"]
    source = str(pg_conn.execute("INSERT INTO task_sources(task_id,source,source_key,label,source_message_id) "
        "VALUES (%s,'chat','test-key','Testing evidence',%s) RETURNING id",(task,mid)).fetchone()["id"])
    pg_conn.execute("UPDATE state_change_proposals SET inbox_message_id=NULL,evidence_refs=%s::jsonb WHERE id=%s",
                    (json.dumps([{"task_source_id":source}]),proposal))
    saved = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    assert saved["snapshot"]["attention"]
    pg_conn.execute("UPDATE task_sources SET observed_at=observed_at+interval '1 day' WHERE id=%s",(source,))
    assert reviews.get(pg_conn,org_id,lead,str(saved["id"]))["snapshot"]["attention"]
    replacement = str(pg_conn.execute("INSERT INTO inbox_messages(org_id,source,body) "
        "VALUES (%s,'chat','A different public source') RETURNING id",(org_id,)).fetchone()["id"])
    pg_conn.execute("UPDATE task_sources SET source_message_id=%s WHERE id=%s",(replacement,source))
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s",(mid,))
    assert reviews.get(pg_conn,org_id,lead,str(saved["id"]))["snapshot"]["attention"] == []


def test_meeting_bookkeeping_does_not_hide_history_but_source_edits_do(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    _,proposal,_ = evidence(pg_conn,org_id,pid)
    meeting = str(pg_conn.execute("INSERT INTO meeting_records(org_id,source,title,project_id,status) "
        "VALUES (%s,'manual','Vendor meeting',%s,'processed') RETURNING id",(org_id,pid)).fetchone()["id"])
    pg_conn.execute("UPDATE state_change_proposals SET inbox_message_id=NULL,evidence_refs=%s::jsonb WHERE id=%s",
                    (json.dumps([{"meeting_id":meeting}]),proposal))
    saved = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    assert saved["snapshot"]["attention"]
    pg_conn.execute("UPDATE meeting_records SET process_attempts=process_attempts+1 WHERE id=%s",(meeting,))
    assert reviews.get(pg_conn,org_id,lead,str(saved["id"]))["snapshot"]["attention"]
    pg_conn.execute("UPDATE meeting_records SET title='Corrected meeting source' WHERE id=%s",(meeting,))
    assert reviews.get(pg_conn,org_id,lead,str(saved["id"]))["snapshot"]["attention"] == []


def test_corrections_create_revisions_and_drafts_do_not_replace_latest(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    first = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s",(pid,))
    second = prepare(pg_conn,org_id,lead,now=NOW+timedelta(minutes=2))
    assert second["revision"] == 2 and second["series_id"] == first["series_id"]
    assert reviews.latest(pg_conn,org_id,lead,str(first["series_id"]))["id"] == first["id"]
    second = publish(pg_conn,org_id,lead,second,now=NOW+timedelta(minutes=3))
    assert reviews.latest(pg_conn,org_id,lead,str(first["series_id"]))["id"] == second["id"]
    assert reviews.get(pg_conn,org_id,lead,str(first["id"]))["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-01"


def test_only_preparer_can_publish_and_old_draft_cannot_displace_newer_publication(pg_conn,org_id,lead):
    old = prepare(pg_conn,org_id,lead)
    other = colleague(pg_conn,org_id)
    with pytest.raises(ValueError,match="unavailable"):
        publish(pg_conn,org_id,other,old)
    newer = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    with pytest.raises(ValueError,match="newer revision"):
        publish(pg_conn,org_id,lead,old)


def test_publication_requires_exact_digest_confirmation_and_stable_retry(pg_conn,org_id,lead):
    draft = prepare(pg_conn,org_id,lead)
    with pytest.raises(ValueError,match="confirm"):
        publish(pg_conn,org_id,lead,draft,confirmed=False)
    with pytest.raises(ValueError,match="identity"):
        publish(pg_conn,org_id,lead,draft,snapshot_hash="0"*64)
    key = str(uuid4())
    published = publish(pg_conn,org_id,lead,draft,request_id=key)
    assert publish(pg_conn,org_id,lead,draft,request_id=key) == published
    with pytest.raises(ValueError,match="already published"):
        publish(pg_conn,org_id,lead,draft)


def test_frozen_content_and_published_metadata_cannot_be_updated(pg_conn,org_id,lead):
    draft = prepare(pg_conn,org_id,lead)
    with pytest.raises(psycopg.errors.RaiseException):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE portfolio_review_revisions SET title='Rewritten' WHERE id=%s",(draft["id"],))
    published = publish(pg_conn,org_id,lead,draft)
    with pytest.raises(psycopg.errors.RaiseException):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE portfolio_review_revisions SET published_at=published_at+interval '1 minute' WHERE id=%s",(published["id"],))


@pytest.mark.parametrize("change",["membership","portfolio"])
def test_membership_or_portfolio_access_removal_blocks_existing_mcp_session(pg_conn,org_id,lead,change):
    published = publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    app = build_server(org_id,lead,connect=lambda:nullcontext(pg_conn))
    if change == "membership":
        pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s",(org_id,lead))
    else:
        pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=false,is_owner=false WHERE org_id=%s AND user_id=%s",(org_id,lead))
    result = asyncio.run(app.call_tool("get_portfolio_review",{"review_id":str(published["id"])}))
    assert "error" in json.loads(result.content[0].text)
    with pytest.raises(PermissionError):
        reviews.list_reviews(pg_conn,org_id,lead)


def test_period_validates_and_decisions_outside_it_are_omitted(pg_conn,org_id,lead):
    pid = project(pg_conn,org_id)
    decision = create_decision(pg_conn,org_id=org_id,project_id=pid,decision_text="Earlier decision",actor="Earlier PM")
    pg_conn.execute("UPDATE decision_records SET decided_at=%s WHERE id=%s",(NOW-timedelta(days=5),decision))
    assert prepare(pg_conn,org_id,lead)["snapshot"]["decisions"] == []
    with pytest.raises(ValueError,match="at most"):
        reviews.prepare(pg_conn,org_id,lead,str(uuid4()),END,START)


def test_listing_pages_do_not_expose_snapshot_bodies(pg_conn,org_id,lead):
    for i in range(21):
        prepare(pg_conn,org_id,lead,now=NOW+timedelta(seconds=i))
    page = reviews.list_reviews(pg_conn,org_id,lead)
    assert len(page["reviews"]) == 20 and page["next_before_id"]
    assert all("snapshot" not in r for r in page["reviews"])
    assert len(reviews.list_reviews(pg_conn,org_id,lead,page["next_before_id"])["reviews"]) == 1


def test_mcp_preparation_rejects_a_changed_organization(pg_conn,org_id,lead):
    app = build_server(org_id,lead,connect=lambda:nullcontext(pg_conn))
    result = asyncio.run(app.call_tool("prepare_portfolio_review",{
        "request_id":str(uuid4()),"period_start":START,"period_end":END,"expected_org_id":str(uuid4())}))
    assert "organization changed" in json.loads(result.content[0].text)["error"]
    assert reviews.list_reviews(pg_conn,org_id,lead)["reviews"] == []


def test_real_approval_is_preserved_for_a_second_pm_after_the_live_date_moves(pg_conn,org_id,lead):
    from pmo_agents.state_change_execution import accept_state_change_proposal
    pid=project(pg_conn,org_id)
    _,proposal,_=evidence(pg_conn,org_id,pid)
    accepted=accept_state_change_proposal(pg_conn,org_id,proposal,reviewed_by="Priya",accepted_by_user_id=lead)
    assert accepted["applied"] is True
    saved=publish(pg_conn,org_id,lead,prepare(pg_conn,org_id,lead))
    assert saved["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-15"
    assert saved["snapshot"]["decisions"][0]["actor"] == "Priya"
    assert saved["snapshot"]["decisions"][0]["applied_change"]["value"] == "2027-05-15"
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s",(pid,))
    second=colleague(pg_conn,org_id)
    app=build_server(org_id,second,connect=lambda:nullcontext(pg_conn))
    result=asyncio.run(app.call_tool("get_portfolio_review",{"review_id":saved["id"]}))
    reopened=json.loads(result.content[0].text)
    assert reopened["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-15"
    assert reopened["snapshot"]["decisions"][0]["actor"] == "Priya"


def test_concurrent_preparations_allocate_distinct_revisions_in_existing_series():
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from psycopg.rows import dict_row
    org,user1,user2=None,None,None
    with psycopg.connect(settings.test_database_url,row_factory=dict_row) as a, \
         psycopg.connect(settings.test_database_url,row_factory=dict_row) as b:
        try:
            org=str(a.execute("INSERT INTO orgs(name) VALUES ('Concurrent review test') RETURNING id").fetchone()["id"])
            user1,user2=colleague(a,org),colleague(a,org)
            prepare(a,org,user1)
            a.commit()
            a.execute("SET LOCAL lock_timeout='5s'")
            b.execute("SET LOCAL lock_timeout='5s'")
            second=prepare(a,org,user1)
            started=Event()
            def another():
                started.set()
                result=prepare(b,org,user2)
                b.commit()
                return result
            with ThreadPoolExecutor(max_workers=1) as pool:
                try:
                    future=pool.submit(another)
                    assert started.wait(2)
                    with pytest.raises(TimeoutError):
                        future.result(timeout=0.1)
                    a.commit()
                    third=future.result(timeout=8)
                    assert second["series_id"] == third["series_id"]
                    assert (second["revision"],third["revision"]) == (2,3)
                finally:
                    a.rollback()  # Always release the lock before waiting for the other thread.
        finally:
            a.rollback();b.rollback()
            if org:
                a.execute("DELETE FROM orgs WHERE id=%s",(org,))
            for user in (user1,user2):
                if user:
                    a.execute("DELETE FROM users WHERE id=%s",(user,))
            a.commit()
