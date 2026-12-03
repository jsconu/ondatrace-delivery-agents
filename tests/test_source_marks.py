"""Which tool evidence came from, for its mark on findings and Today (pmo_agents/source_marks.py)."""
from pmo_agents import source_marks as sm


def test_reads_the_tool_from_a_claude_saved_update():
    assert sm.tool_for("other", "monday.com (saved by Claude)") == "monday"
    assert sm.tool_for("other", "Jira (saved by Claude)") == "jira"
    assert sm.tool_for("chat", "Slack (saved by ChatGPT)") == "slack"
    assert sm.saved_by("monday.com (saved by Claude)") == "saved by Claude"


def test_reads_the_tool_from_a_stored_source():
    assert sm.tool_for("jira", "Raj Patel") == "jira"
    assert sm.tool_for("outlook_email", None) == "outlook"
    assert sm.saved_by("Raj Patel") is None


def test_unknown_tools_get_no_mark():
    assert sm.tool_for("other", "uploaded file (saved by Claude)") is None
    assert sm.tool_for("manual", None) is None
    assert sm.tool_for(None, None) is None


def test_every_tool_has_a_label_and_colour():
    for key, (label, colour, path) in sm.TOOLS.items():
        assert label and colour.startswith("#"), key
        assert path is None or path.startswith("M"), key


def test_attach_source_tools_names_each_cited_tool_once_in_order(pg_conn):
    org = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Acme') RETURNING id").fetchone()["id"]

    def message(author):
        return str(pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'other', %s, 'x') RETURNING id",
            (org, author)).fetchone()["id"])

    jira, monday, jira2 = message("Jira (saved by Claude)"), message("monday.com (saved by Claude)"), message("Jira (saved by Claude)")
    item = {"evidence_refs": [{"inbox_message_id": m} for m in (monday, jira, jira2)]}
    hidden = {"takeaway_only": True, "evidence_refs": [{"inbox_message_id": jira}]}
    sm.attach_source_tools(pg_conn, str(org), [item, hidden])
    assert item["source_tools"] == [{"key": "monday", "label": "monday.com"}, {"key": "jira", "label": "Jira"}]
    assert hidden["source_tools"] == []
