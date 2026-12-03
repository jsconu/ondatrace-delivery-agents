"""Quiet findings fold out of Today's list: low-severity portfolio findings that nothing new has
touched for QUIET_AFTER. They stay open and come back when a new source touches them."""

import json
from datetime import datetime, timedelta, timezone

from pmo_agents.portfolio_intelligence.attention_view import QUIET_AFTER, AttentionView
from tests.fixtures.portfolio_fixtures import seed_project

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def _owner(conn, org):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES ('q-owner@example.com', 'x') RETURNING id").fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (uid, org))
    return uid


def _source(conn, org, at):
    return str(conn.execute("INSERT INTO inbox_messages (org_id, source, body, occurred_at) VALUES (%s, 'slack', 'x', %s) "
                            "RETURNING id", (org, at)).fetchone()["id"])


def _finding(conn, org, project, headline, severity, seen_days_ago, source_id, kind="portfolio_insight"):
    return str(conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, affected_project_ids, "
        "evidence_refs, first_observed_at) VALUES (%s, %s, %s, %s, 'x', %s::jsonb, %s::jsonb, %s) RETURNING id",
        (org, kind, severity, headline, json.dumps([project]),
         json.dumps([{"inbox_message_id": source_id}]), NOW - timedelta(days=seen_days_ago))).fetchone()["id"])


def test_quiet_low_findings_fold_and_medium_or_high_ones_never_do(pg_conn, org_id):
    owner, project = _owner(pg_conn, org_id), seed_project(pg_conn, org_id, "Vega", status="finalized")
    old = _source(pg_conn, org_id, NOW - timedelta(days=5))
    recent = _source(pg_conn, org_id, NOW - timedelta(days=1))
    _finding(pg_conn, org_id, project, "Thin slack before the app store review", "low", 5, old)
    _finding(pg_conn, org_id, project, "Cutover now on the day UAT ends", "high", 5, old)
    _finding(pg_conn, org_id, project, "Vendor contract lapses Oct 31 unless renewed", "medium", 5, old)
    _finding(pg_conn, org_id, project, "Tester gap, mentioned again yesterday", "medium", 5, recent)
    _finding(pg_conn, org_id, project, "New this morning", "low", 0, old)
    view = AttentionView(pg_conn, org_id, owner, as_of=NOW)
    shown = [i["headline"] for i in view.queue(limit=20)]
    assert "Thin slack before the app store review" not in shown
    assert {"Cutover now on the day UAT ends", "Tester gap, mentioned again yesterday", "New this morning",
            "Vendor contract lapses Oct 31 unless renewed"} <= set(shown)
    assert [i["headline"] for i in view.quiet_items()] == ["Thin slack before the app store review"]
    assert view.count() == 4                                    # the folded one isn't counted on Today


def test_a_new_source_brings_a_quiet_finding_back(pg_conn, org_id):
    owner, project = _owner(pg_conn, org_id), seed_project(pg_conn, org_id, "Vega", status="finalized")
    fid = _finding(pg_conn, org_id, project, "Thin slack before the app store review", "low", 6,
                   _source(pg_conn, org_id, NOW - timedelta(days=6)))
    assert AttentionView(pg_conn, org_id, owner, as_of=NOW).quiet_items()
    fresh = _source(pg_conn, org_id, NOW - timedelta(hours=2))
    pg_conn.execute("UPDATE portfolio_findings SET evidence_refs = evidence_refs || %s::jsonb WHERE id = %s",
                    (json.dumps([{"inbox_message_id": fresh}]), fid))
    view = AttentionView(pg_conn, org_id, owner, as_of=NOW)
    assert [i["headline"] for i in view.queue(limit=5)] == ["Thin slack before the app store review"]
    assert view.quiet_items() == []


def test_other_kinds_of_findings_are_not_folded(pg_conn, org_id):
    owner, project = _owner(pg_conn, org_id), seed_project(pg_conn, org_id, "Vega", status="finalized")
    _finding(pg_conn, org_id, project, "Budget estimate exceeds approved budget", "medium", 10,
             _source(pg_conn, org_id, NOW - timedelta(days=10)), kind="contradiction")
    assert [i["headline"] for i in AttentionView(pg_conn, org_id, owner, as_of=NOW).queue(limit=5)] == [
        "Budget estimate exceeds approved budget"]
    assert QUIET_AFTER == timedelta(days=3)
