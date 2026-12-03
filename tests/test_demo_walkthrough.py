"""The staged design-partner demo (scripts/demo_walkthrough.py) produces what each stage claims.

Each stage's own checks are the assertions: a delay spreads to the linked project, a source conflict
reaches Today without changing the plan, a human decision resolves it, and later evidence records the
decision's outcome. Runs on the offline stand-in model, so it costs nothing."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import demo_walkthrough  # noqa: E402

from pmo_agents import mcp_server  # noqa: E402


def test_every_stage_produces_what_it_claims(pg_conn):
    lines = []
    results = demo_walkthrough.run(pg_conn, out=lines.append)
    failed = [f"{stage}: {name}" for stage, name, passed in results if not passed]
    assert not failed, "\n".join(failed + [""] + lines)
    assert {stage for stage, _, _ in results} == {title for title, _, _ in demo_walkthrough.STAGES}


def test_schedule_evidence_is_named_and_described(pg_conn):
    """The overdue task behind the Platform API impact is shown as schedule evidence, not "Unknown source"."""
    demo_walkthrough.run(pg_conn, out=lambda line: None)
    org_id = str(pg_conn.execute(
        "SELECT id FROM orgs WHERE name = %s", (demo_walkthrough.DEMO_ORG_NAME,),
    ).fetchone()["id"])
    user_id = mcp_server.member_user_id(pg_conn, org_id, demo_walkthrough.DEMO_EMAIL)
    items = mcp_server.what_needs_attention(pg_conn, org_id, user_id, limit=20)["items"]
    impact = next(i for i in items if i["headline"] == demo_walkthrough.CROSS_PROJECT)
    detail = mcp_server.get_attention_item(pg_conn, org_id, user_id, impact["item_type"], impact["item_id"])
    labels = [e.get("source") for e in detail["evidence"]]
    assert "Unknown source" not in labels
    assert any("Complete authentication endpoint" in (e.get("quoted_source_data") or "") for e in detail["evidence"])
