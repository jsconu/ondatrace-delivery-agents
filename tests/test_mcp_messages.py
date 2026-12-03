from contextlib import contextmanager
from uuid import uuid4
import pytest
import psycopg
from psycopg.rows import dict_row
from pmo_agents import mcp_messages as messages
from pmo_agents.config import settings
from scripts.mcp_examples import seed

@pytest.mark.parametrize("fails", [False, True])
def test_external_send_commits_claim_and_never_repeats(monkeypatch, fails):
    sent = []
    @contextmanager
    def connect():
        with psycopg.connect(settings.test_database_url, row_factory=dict_row) as c:
            yield c
    with connect() as c:
        world = seed(c)
        org, actor = world["org"], world["user"]
        finding = str(c.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation) "
            "VALUES(%s,'outcome_follow_up','Check the due date','The dates differ') RETURNING id",(org,)).fetchone()["id"])
        draft, connection = str(uuid4()), str(uuid4())
    try:
        monkeypatch.setattr(messages,"choices",lambda *args:[dict(id=connection,transport="outlook",label="My email")])
        def deliver(*args):
            with connect() as c:
                assert c.execute("SELECT status FROM mcp_message_drafts WHERE id=%s",(draft,)).fetchone()["status"] == "sending"
            sent.append(args[-1])
            if fails:
                raise TimeoutError()
            return dict(sent=True,external_message_id="receipt")
        monkeypatch.setattr(messages.email_tools,"send_email",deliver)
        with connect() as c:
            prepared=messages.prepare(c,org,actor,finding,connection,"outlook","owner@example.com","Date check",
                                      "Please verify the date.",draft)
            assert prepared["body"] == "Please verify the date."
            with pytest.raises(ValueError):
                messages.prepare(c,org,actor,finding,connection,"outlook","owner@example.com","Changed","Different",draft)
        first = messages.send(connect,org,actor,draft)
        assert first["status"] == ("uncertain" if fails else "accepted")
        assert messages.send(connect,org,actor,draft)["status"] == first["status"]
        assert sent == ["Please verify the date."]
        with pytest.raises(PermissionError):
            messages.send(connect,org,str(uuid4()),draft)
    finally:
        with connect() as c:
            c.execute("DELETE FROM orgs WHERE id=%s",(org,))
            c.execute("DELETE FROM users WHERE id=%s",(actor,))
