"""The card shows plain context under a finding's reason (pmo_agents/mcp_finding_context.py)."""
from datetime import datetime, timezone

from pmo_agents import mcp_finding_context
from pmo_agents.mcp_server import get_attention_item, what_needs_attention
from tests.test_mcp_server import _linked_risk


def test_every_finding_detail_carries_context_lines(pg_conn, org_id, member_id):
    _linked_risk(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    context = get_attention_item(pg_conn, org_id, member_id, item["item_type"], item["item_id"])["context"]
    assert context[0] == "Knock-on effect for API Program, Customer Launch."
    assert any(line.startswith("First noticed ") for line in context)


def test_a_decision_follow_through_recheck_explains_the_decision_expectation_and_recheck(pg_conn, org_id):
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') "
                                  "RETURNING id", (org_id,)).fetchone()["id"])
    decision = str(pg_conn.execute(
        "INSERT INTO decision_records (org_id, project_id, decision_text, actor, decided_at) "
        "VALUES (%s, %s, 'Move the Portal target to November 21.', 'Morgan', '2026-11-08T15:00:00Z') RETURNING id",
        (org_id, project)).fetchone()["id"])
    detail = {
        "kind": "outcome_follow_up", "projects": [{"name": "Portal"}], "currently_supported": False,
        "diffusion": {"decision_id": decision, "label": "the project date in an email",
                      "expected_value": "2026-11-21", "observed_value": "2026-12-02"},
        "first_observed_at": datetime(2026, 11, 9, tzinfo=timezone.utc),
        "last_observed_at": datetime(2026, 11, 10, tzinfo=timezone.utc),
        "evidence": [{"source_label": "Email", "author": "Priya", "occurred_at": "2026-11-09T12:00:00Z"}],
    }
    assert mcp_finding_context.lines(pg_conn, org_id, detail) == [
        "Check a past decision for Portal.",
        "The decision by Morgan on Nov 8, 2026: Move the Portal target to November 21.",
        "Ondatrace checks that the project date in an email shows Nov 21, 2026. The last reading showed Dec 2, 2026.",
        "Why it needs a recheck: the latest scan of the sources didn't find this again. The source may have changed, "
        "or it wasn't part of that scan. Open the source to confirm before you act.",
        "First noticed Nov 9, 2026, last seen Nov 10, 2026.",
        "Based on 1 source: Email from Priya (Nov 9, 2026).",
    ]
