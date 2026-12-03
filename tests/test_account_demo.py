from uuid import uuid5

import pytest

from pmo_agents.account_demo import NAME, NAMESPACE, seed
from pmo_agents.config import settings
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents import portfolio_reviews


def test_existing_account_gets_isolated_clickable_demo_without_model_or_notifications(pg_conn,org_id,member_id,monkeypatch):
    monkeypatch.setattr(settings,"server_ai_enabled",False)
    before = dict(pg_conn.execute("SELECT * FROM users WHERE id=%s",(member_id,)).fetchone())
    result = seed(pg_conn," MEMBER@EXAMPLE.COM ")
    demo = result["org_id"]
    assert demo!=org_id and result["name"]==NAME
    assert result["tasks"]==9 and result["proposals"]==3 and result["published_reviews"]==1
    assert result["automation_enabled"] is False
    assert dict(pg_conn.execute("SELECT * FROM users WHERE id=%s",(member_id,)).fetchone())==before
    assert pg_conn.execute("SELECT count(*) AS n FROM user_orgs WHERE user_id=%s",(member_id,)).fetchone()["n"]==2
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id=%s",(org_id,)).fetchone()["n"]==0
    queue=AttentionView.for_member(pg_conn,demo,member_id).shared_queue(10)
    assert len(queue)==3
    review=portfolio_reviews.list_reviews(pg_conn,demo,member_id)["reviews"][0]
    saved=portfolio_reviews.get(pg_conn,demo,member_id,str(review["id"]))
    assert len(saved["snapshot"]["projects"])==3
    assert len(saved["snapshot"]["attention"])==3
    assert len(saved["snapshot"]["decisions"])==1
    assert len(saved["snapshot"]["followups"])==1
    assert pg_conn.execute("SELECT count(*) AS n FROM org_connectors WHERE org_id=%s",(demo,)).fetchone()["n"]==0
    assert pg_conn.execute("SELECT count(*) AS n FROM support_cases WHERE org_id=%s",(demo,)).fetchone()["n"]==0


def test_rerun_preserves_demo_edits(pg_conn,member_id):
    first=seed(pg_conn,"member@example.com")
    pg_conn.execute("UPDATE tasks SET title='Demo edit retained' WHERE id=(SELECT t.id FROM tasks t JOIN projects p ON p.id=t.project_id WHERE p.org_id=%s LIMIT 1)",(first["org_id"],))
    again=seed(pg_conn,"member@example.com")
    assert again["reused"] and again["org_id"]==first["org_id"]
    assert again["tasks"]==9 and again["published_reviews"]==1
    assert pg_conn.execute("SELECT count(*) AS n FROM tasks WHERE title='Demo edit retained'").fetchone()["n"]==1


def test_missing_account_never_creates_user_or_workspace(pg_conn,org_id):
    with pytest.raises(ValueError,match="existing account"):
        seed(pg_conn,"unknown-demo@example.com")
    assert pg_conn.execute("SELECT count(*) AS n FROM orgs WHERE name=%s",(NAME,)).fetchone()["n"]==0


def test_existing_identity_mismatch_fails_closed(pg_conn,member_id):
    demo=str(uuid5(NAMESPACE,member_id+":account-demo-v1"))
    pg_conn.execute("INSERT INTO orgs(id,name) VALUES (%s,'Unrelated workspace')",(demo,))
    with pytest.raises(ValueError,match="identity differs"):
        seed(pg_conn,"member@example.com")


def test_failure_rolls_back_every_added_row(pg_conn,member_id,monkeypatch):
    def fail(*a,**kw):
        raise RuntimeError("Synthetic late failure")
    monkeypatch.setattr(portfolio_reviews,"publish",fail)
    with pytest.raises(RuntimeError,match="late failure"):
        seed(pg_conn,"member@example.com")
    assert pg_conn.execute("SELECT count(*) AS n FROM orgs WHERE name=%s",(NAME,)).fetchone()["n"]==0
