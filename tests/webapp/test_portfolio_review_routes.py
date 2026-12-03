from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pmo_agents import portfolio_reviews
from pmo_agents.config import settings


def form():
    today = datetime.now(timezone.utc).date().isoformat()
    return {"request_id":str(uuid4()),"period_start":today,"period_end":today,"title":"Friday portfolio review"}


def test_web_prepares_previews_and_explicitly_publishes_same_id(client,org_id,pg_conn,monkeypatch):
    monkeypatch.setattr(settings,"server_ai_enabled",False)
    response = client.post(f"/orgs/{org_id}/portfolio/reviews/prepare",data=form())
    assert response.status_code == 200
    assert "Publish this revision" in response.text
    row = pg_conn.execute("SELECT * FROM portfolio_review_revisions WHERE org_id=%s",(org_id,)).fetchone()
    link = f"/orgs/{org_id}/portfolio/reviews/{row['id']}"
    request = {"request_id":str(uuid4()),"snapshot_hash":row["snapshot_hash"]}
    assert client.post(link+"/publish",data=request).status_code == 409
    request["confirm"] = "true"
    published = client.post(link+"/publish",data=request)
    assert published.status_code == 200 and "Publish this revision" not in published.text
    assert str(row["id"]) in published.text
    latest = client.get(f"/orgs/{org_id}/portfolio/reviews/series/{row['series_id']}")
    assert latest.status_code == 200 and str(row["id"]) in latest.text


def test_another_members_draft_is_not_available_in_browser(client,org_id,pg_conn,member_id):
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=true WHERE user_id=%s AND org_id=%s",(member_id,org_id))
    draft = portfolio_reviews.prepare(pg_conn,org_id,member_id,**{
        "request_id":str(uuid4()),"period_start":form()["period_start"],"period_end":form()["period_end"]})
    assert client.get(draft["web_path"]).status_code == 404
    assert client.get(draft["web_path"]+"/export.txt").status_code == 404


def test_review_titles_are_escaped_in_web_and_pdf(client,org_id,pg_conn,fake_pdf_renderer):
    data = {**form(),"title":"<script>window.hacked=true</script>"}
    response = client.post(f"/orgs/{org_id}/portfolio/reviews/prepare",data=data)
    assert response.status_code == 200
    assert "<script>window.hacked=true</script>" not in response.text
    assert "&lt;script&gt;" in response.text
    row = pg_conn.execute("SELECT id FROM portfolio_review_revisions WHERE org_id=%s",(org_id,)).fetchone()
    assert client.get(f"/orgs/{org_id}/portfolio/reviews/{row['id']}/export.pdf").status_code == 200
    assert data["title"] not in fake_pdf_renderer.rendered_html[-1]
    assert "&lt;script&gt;" in fake_pdf_renderer.rendered_html[-1]


def test_exports_pin_id_and_record_content_free_audit(client,org_id,pg_conn):
    client.post(f"/orgs/{org_id}/portfolio/reviews/prepare",data=form())
    row = pg_conn.execute("SELECT * FROM portfolio_review_revisions WHERE org_id=%s",(org_id,)).fetchone()
    link = f"/orgs/{org_id}/portfolio/reviews/{row['id']}"
    text = client.get(link+"/export.txt")
    pdf = client.get(link+"/export.pdf")
    assert text.status_code == pdf.status_code == 200
    assert str(row["id"]) in text.text and "Revision 1" in text.text
    assert "no-store" in text.headers["cache-control"] and "no-store" in pdf.headers["cache-control"]
    records = pg_conn.execute("SELECT object_type,object_id,action,destination FROM resource_access_events "
                              "WHERE org_id=%s",(org_id,)).fetchall()
    assert len(records) == 2
    assert all(r["object_type"] == "portfolio_review" and r["object_id"] == row["id"] for r in records)
    assert {r["action"] for r in records} == {"export_pdf","export_document"}


def test_portfolio_toggle_is_enforced_for_review_routes(client,org_id,pg_conn,test_user):
    pg_conn.execute("UPDATE user_orgs SET is_owner=false,can_access_portfolio=false WHERE user_id=%s AND org_id=%s",(test_user["id"],org_id))
    assert client.get(f"/orgs/{org_id}/portfolio/reviews").status_code == 403
    assert client.post(f"/orgs/{org_id}/portfolio/reviews/prepare",data=form()).status_code == 403


def test_other_organization_review_id_is_not_visible(client,org_id,pg_conn,test_user):
    other = str(pg_conn.execute("INSERT INTO orgs(name,is_pilot,billing_exempt) VALUES ('Other review org',true,true) RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs(org_id,user_id,is_owner) VALUES (%s,%s,true)",(other,test_user["id"]))
    draft = portfolio_reviews.prepare(pg_conn,other,str(test_user["id"]),str(uuid4()),form()["period_start"],form()["period_end"])
    assert client.get(f"/orgs/{org_id}/portfolio/reviews/{draft['id']}").status_code == 404


def test_source_revocation_redacts_browser_and_both_exports(client,org_id,pg_conn,test_user,fake_pdf_renderer):
    from pmo_agents.state_change_proposals import create_state_change_proposal
    pid=str(pg_conn.execute("INSERT INTO projects(org_id,project_name,status) VALUES (%s,'Shared launch','finalized') RETURNING id",(org_id,)).fetchone()["id"])
    mid=str(pg_conn.execute("INSERT INTO inbox_messages(org_id,source,body) VALUES (%s,'chat','Testing evidence') RETURNING id",(org_id,)).fetchone()["id"])
    create_state_change_proposal(pg_conn,org_id=org_id,project_id=pid,target_type="project",target_id=pid,
        field_name="target_completion_date",proposed_value="2027-05-15",rationale="Withdrawn sensitive rationale",
        evidence_refs=[{"message_id":mid}])
    draft=portfolio_reviews.prepare(pg_conn,org_id,str(test_user["id"]),str(uuid4()),form()["period_start"],form()["period_end"])
    saved=portfolio_reviews.publish(pg_conn,org_id,str(test_user["id"]),str(draft["id"]),draft["snapshot_hash"],str(uuid4()),confirmed=True)
    assert "Withdrawn sensitive rationale" in client.get(saved["web_path"]).text
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s",(mid,))
    assert "Withdrawn sensitive rationale" not in client.get(saved["web_path"]).text
    assert "Withdrawn sensitive rationale" not in client.get(saved["web_path"]+"/export.txt").text
    assert client.get(saved["web_path"]+"/export.pdf").status_code == 200
    assert "Withdrawn sensitive rationale" not in fake_pdf_renderer.rendered_html[-1]


def test_export_pause_blocks_pdf_and_text_before_rendering_or_audit(client,org_id,pg_conn,monkeypatch,fake_pdf_renderer):
    client.post(f"/orgs/{org_id}/portfolio/reviews/prepare",data=form())
    row=pg_conn.execute("SELECT id FROM portfolio_review_revisions WHERE org_id=%s",(org_id,)).fetchone()
    monkeypatch.setattr(settings,"pilot_paused_features",["exports"])
    link=f"/orgs/{org_id}/portfolio/reviews/{row['id']}"
    page=client.get(link)
    assert page.status_code == 200
    assert "Downloads are not enabled" in page.text
    assert 'href="'+link+'/export.pdf"' not in page.text
    assert client.get(link+"/export.pdf").status_code == 404
    assert client.get(link+"/export.txt").status_code == 404
    assert fake_pdf_renderer.rendered_html == []
    assert pg_conn.execute("SELECT count(*) AS n FROM resource_access_events WHERE org_id=%s",(org_id,)).fetchone()["n"] == 0
