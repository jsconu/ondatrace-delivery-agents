from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import re

import pytest

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.source_access import set_message_access
from tests.fixtures.portfolio_fixtures import seed_project


def finding(conn, org, pid, *, status="open", headline="Launch review", refs=None, opened=None):
    return str(conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
        "affected_project_ids, evidence_refs, status, first_observed_at) "
        "VALUES (%s, 'shared_risk', 'high', %s, 'Check delivery evidence', %s::jsonb, %s::jsonb, %s, "
        "COALESCE(%s, now())) RETURNING id",
        (org, headline, json.dumps([pid]), json.dumps(refs or []), status, opened),
    ).fetchone()["id"])


def test_completion_is_searchable_and_reopen_returns_it_to_today(client, pg_conn, org_id, test_user):
    pid = seed_project(pg_conn, org_id, "Customer Launch")
    fid = finding(pg_conn, org_id, pid)
    # Operational metadata must work with optional analytics disabled.
    pg_conn.execute("UPDATE users SET analytics_opt_out = true WHERE id = %s", (test_user["id"],))
    url = f"/orgs/{org_id}/attention/findings/{fid}"
    assert client.post(url + "/status", data={"status": "resolved"}, follow_redirects=False).status_code == 303
    response = client.get(f"/orgs/{org_id}/today/history?status=completed&q=Customer")
    assert response.status_code == 200
    assert "Launch review" in response.text and "1 suggestion found" in response.text
    assert test_user["email"] in response.text and "Review date not recorded" not in response.text
    assert client.post(url + "/status", data={"status": "resolved"}, follow_redirects=False).status_code == 404
    assert "Reopen for review" in client.get(f"/orgs/{org_id}/today/items/finding/{fid}").text
    assert client.post(url + "/reopen", follow_redirects=False).status_code == 303
    assert "0 suggestions found" in client.get(f"/orgs/{org_id}/today/history").text
    events = pg_conn.execute("SELECT status, reviewed_by FROM attention_finding_reviews WHERE finding_id = %s ORDER BY id", (fid,)).fetchall()
    assert [e["status"] for e in events] == ["resolved", "open"]
    assert all(e["reviewed_by"] == test_user["email"] for e in events)


def test_not_relevant_is_separate_from_completed(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Delivery")
    fid = finding(pg_conn, org_id, pid)
    client.post(f"/orgs/{org_id}/attention/findings/{fid}/status", data={"status": "dismissed"})
    today = client.get(f"/orgs/{org_id}/today").text
    assert f'/today/history">History</a>' in today
    assert f'/orgs/{org_id}/today/history?status=completed">View completed suggestions</a>' in today
    assert '<nav class="today-history-shortcuts small" aria-label="Suggestion history">' in today
    assert f'/orgs/{org_id}/today/history?status=completed">Completed suggestions</a>' in today
    assert today.index('today-history-shortcuts') < today.index('id="today-cards"')
    assert f'/orgs/{org_id}/today/history?status=not_relevant">View dismissed suggestions</a>' in today
    assert "<h1>Dismissed suggestions</h1>" in client.get(f"/orgs/{org_id}/today/history?status=not_relevant").text
    assert "Launch review" in client.get(f"/orgs/{org_id}/today/history?status=not_relevant").text
    assert "Launch review" not in client.get(f"/orgs/{org_id}/today/history?status=completed").text


@pytest.mark.parametrize("status,title,visible,hidden", [
    ("not_relevant", "Dismissed suggestions", "Dismissed launch", "Completed launch"),
    ("completed", "Completed suggestions", "Completed launch", "Dismissed launch"),
])
def test_clearing_history_search_keeps_the_selected_status(client, pg_conn, org_id, status, title, visible, hidden):
    pid = seed_project(pg_conn, org_id, "Delivery")
    finding(pg_conn, org_id, pid, status="dismissed", headline="Dismissed launch")
    finding(pg_conn, org_id, pid, status="resolved", headline="Completed launch")
    response = client.get(
        f"/orgs/{org_id}/today/history?status={status}&q=missing&project={pid}&start=2099-01-01&page=2"
    )
    assert response.status_code == 200 and "0 suggestions found" in response.text
    clear_url = re.search(r'href="([^"]+)">Clear search filters</a>', response.text).group(1)
    response = client.get(clear_url)
    assert response.status_code == 200 and f"<h1>{title}</h1>" in response.text
    assert "1 suggestion found" in response.text and "page 1" in response.text
    assert visible in response.text and hidden not in response.text
    all_url = re.search(r'href="([^"]+)">View all reviewed suggestions</a>', response.text).group(1)
    response = client.get(all_url)
    assert "2 suggestions found" in response.text and visible in response.text and hidden in response.text


def test_dismissed_search_matches_displayed_change_titles_without_hydrating_detail_pages(pg_conn, org_id, test_user, monkeypatch):
    from tests.test_execution_graph import task
    pid = seed_project(pg_conn, org_id, 'Launch')
    tid = task(pg_conn, pid, 'Stage the external release')
    pg_conn.execute("INSERT INTO state_change_proposals (org_id, project_id, target_id, target_type, field_name, proposed_value, rationale, status, reviewed_at) "
                    "VALUES (%s, %s, %s, 'task', 'owner', '\"Beth\"', 'Coverage', 'rejected', now())", (org_id, pid, tid))
    view = AttentionView(pg_conn, org_id, str(test_user['id']))
    def forbidden(*args, **kwargs):
        raise AssertionError('History must use batched labels, not hydrate complete detail pages')
    monkeypatch.setattr(view, 'item', forbidden)
    result = view.history(query='external release', status='not_relevant', zone=ZoneInfo('UTC'))
    assert result['count'] == 1 and 'external release' in result['items'][0]['headline']


def test_dismissed_contradiction_can_be_found_by_its_displayed_title(client, pg_conn, org_id):
    from tests.webapp.test_today_item_routes import _conflict
    fid = _conflict(pg_conn, org_id)
    client.post(f'/orgs/{org_id}/attention/findings/{fid}/status', data={'status': 'dismissed'})
    response = client.get(f'/orgs/{org_id}/today/history?status=not_relevant&q=Conflicting+target+completion')
    assert response.status_code == 200
    assert '1 suggestion found' in response.text and 'Conflicting target completion date' in response.text
    # Distinct historical items can point at the same contradiction; every title
    # must be described, rather than overwriting all but the last item in a batch.
    pg_conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, headline, explanation, affected_project_ids, evidence_refs, status) "
                    "SELECT org_id, finding_type, headline, explanation, affected_project_ids, evidence_refs, status FROM portfolio_findings WHERE id = %s", (fid,))
    response = client.get(f'/orgs/{org_id}/today/history?status=not_relevant&q=Conflicting+target+completion')
    assert '2 suggestions found' in response.text


def test_achieved_decision_keeps_its_recorded_title_and_has_no_pending_decision_actions(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, 'Launch')
    did = str(pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, status, outcome_status, outcome_checked_at) "
                             "VALUES (%s, %s, 'Protect the test window', 'active', 'achieved', now()) RETURNING id", (org_id, pid)).fetchone()['id'])
    text = client.get(f'/orgs/{org_id}/today/history?status=completed&q=test+window').text
    assert 'Protect the test window' in text and 'Decision needed:' not in text
    text = client.get(f'/orgs/{org_id}/today/items/decision/{did}').text
    assert 'This decision has been recorded' in text and 'Recorded outcome: achieved' in text
    assert 'Decision needed:' not in text and 'This task change was approved and applied' not in text


def test_outcome_reviewer_is_not_the_original_decision_actor_and_withdrawal_date_stays_unknown(client, pg_conn, org_id, test_user):
    pid = seed_project(pg_conn, org_id, 'Launch')
    did = str(pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, actor, decided_at, outcome_status) "
                             "VALUES (%s, %s, 'Test coverage decision', 'Original actor', now(), 'pending') RETURNING id", (org_id, pid)).fetchone()['id'])
    response = client.post(f'/orgs/{org_id}/attention/decisions/{did}/outcome', data={'outcome_status': 'achieved', 'summary': 'Verified all coverage'}, follow_redirects=False)
    assert response.status_code == 303
    text = client.get(f'/orgs/{org_id}/today/history?q=coverage').text
    assert test_user['email'] in text and 'Original actor' not in text
    pg_conn.execute("UPDATE decision_records SET status = 'withdrawn' WHERE id = %s", (did,))
    text = client.get(f'/orgs/{org_id}/today/history?q=coverage').text
    assert 'Review date not recorded' in text and 'reviewer not recorded' in text
    assert 'Withdrawn' in text
    assert '0 suggestions found' in client.get(f'/orgs/{org_id}/today/history?status=completed&q=coverage').text


def test_history_checks_source_permissions_before_counts_search_and_projects(client, pg_conn, org_id, test_user, member_user):
    pid = seed_project(pg_conn, org_id, "Hidden project name")
    mid = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'chat', 'Secret') RETURNING id",
                             (org_id,)).fetchone()["id"])
    fid = finding(pg_conn, org_id, pid, status="resolved", headline="Secret launch", refs=[{"message_id": mid}])
    set_message_access(pg_conn, org_id, mid, actor_user_id=str(test_user["id"]), mode="restricted", reader_user_ids=[str(member_user["id"])])
    text = client.get(f"/orgs/{org_id}/today/history?q=Secret").text
    assert "0 suggestions found" in text
    assert "Secret launch" not in text and "Hidden project name" not in text and fid not in text
    assert client.get(f"/orgs/{org_id}/today/items/finding/{fid}").status_code == 404
    set_message_access(pg_conn, org_id, mid, actor_user_id=str(test_user["id"]), mode="restricted", reader_user_ids=[str(test_user["id"])])
    assert "Secret launch" in client.get(f"/orgs/{org_id}/today/history").text
    set_message_access(pg_conn, org_id, mid, actor_user_id=str(test_user["id"]), mode="restricted", reader_user_ids=[str(member_user["id"])])
    assert "Secret launch" not in client.get(f"/orgs/{org_id}/today/history").text


def test_history_scope_and_org_are_enforced(pg_conn, org_id, test_user):
    mine = seed_project(pg_conn, org_id, "My project")
    other = seed_project(pg_conn, org_id, "Other project")
    finding(pg_conn, org_id, mine, status="resolved", headline="Visible")
    finding(pg_conn, org_id, other, status="resolved", headline="Outside scope")
    view = AttentionView(pg_conn, org_id, str(test_user["id"]), only_projects=[mine])
    result = view.history(zone=ZoneInfo("UTC"))
    assert result["count"] == 1 and result["items"][0]["headline"] == "Visible"
    assert view.history(project_id=other, zone=ZoneInfo("UTC"))["count"] == 0


def test_history_pagination_search_dates_and_legacy_metadata(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Delivery")
    for i in range(29):
        finding(pg_conn, org_id, pid, status="resolved", headline=f"Review {i:02}")
    pg_conn.execute("UPDATE portfolio_findings SET reviewed_at = '2026-10-08 01:00+00', reviewed_by = 'reviewer@example.com' WHERE org_id = %s", (org_id,))
    pg_conn.execute("UPDATE orgs SET timezone = 'America/Denver' WHERE id = %s", (org_id,))
    text = client.get(f"/orgs/{org_id}/today/history").text
    assert "29 suggestions found" in text and text.count("View original suggestion") == 25 and "Next" in text
    assert client.get(f"/orgs/{org_id}/today/history?page=2").text.count("View original suggestion") == 4
    assert "29 suggestions found" in client.get(f"/orgs/{org_id}/today/history?start=2026-10-07&end=2026-10-07").text
    assert "0 suggestions found" in client.get(f"/orgs/{org_id}/today/history?start=2026-10-08").text
    finding(pg_conn, org_id, pid, status="resolved", headline="Legacy")
    assert "Review date not recorded" in client.get(f"/orgs/{org_id}/today/history?q=Legacy").text
    assert "0 suggestions found" in client.get(f"/orgs/{org_id}/today/history?q=Legacy&start=2026-01-01").text


def test_history_keeps_external_execution_explicit_and_uses_no_connector_calls(client, pg_conn, org_id, monkeypatch):
    from pmo_agents import guidance, tool_updates
    def forbidden(*args, **kwargs):
        raise AssertionError("History must only read stored data")
    monkeypatch.setattr(guidance, "annotate", forbidden)
    monkeypatch.setattr(tool_updates, "option_for", forbidden)
    pid = seed_project(pg_conn, org_id, "Delivery")
    proposal = str(pg_conn.execute("INSERT INTO state_change_proposals (org_id, project_id, target_type, field_name, proposed_value, rationale, status, reviewed_at) "
        "VALUES (%s, %s, 'project', 'project_name', '\"Launch\"', 'Rename', 'accepted', now()) RETURNING id", (org_id, pid)).fetchone()["id"])
    for status in ("pending", "failed", "applied", "reverted"):
        pg_conn.execute("DELETE FROM outbound_changes WHERE proposal_id = %s", (proposal,))
        pg_conn.execute("INSERT INTO outbound_changes (org_id, tool, record_kind, record_id, field, proposal_id, status) "
                        "VALUES (%s, 'jira', 'issue', 'X-1', 'title', %s, %s)", (org_id, proposal, status))
        text = client.get(f"/orgs/{org_id}/today/history").text
        assert "Accepted in Ondatrace · external update: " + status in text
        assert "0 suggestions found" in client.get(f"/orgs/{org_id}/today/history?status=completed").text


def test_earlier_days_use_local_midnight_and_retain_urgent_counts(pg_conn, org_id, test_user):
    pid = seed_project(pg_conn, org_id, "Delivery")
    now = datetime(2026, 3, 9, 7, tzinfo=timezone.utc)
    old = finding(pg_conn, org_id, pid, opened=datetime(2026, 3, 9, 5, 30, tzinfo=timezone.utc))
    fresh = finding(pg_conn, org_id, pid, opened=datetime(2026, 3, 9, 6, 30, tzinfo=timezone.utc))
    view = AttentionView(pg_conn, org_id, str(test_user["id"]))
    result = view.day_sections(zone=ZoneInfo("America/Denver"), now=now)
    assert [str(i["id"]) for i in result["queue"]] == [fresh]
    assert result["earlier"][0]["day"].isoformat() == "2026-03-08"
    assert result["earlier"][0]["urgent"] == 1 and str(result["earlier"][0]["items"][0]["id"]) == old
    # Re-observation cannot move an old suggestion to today's section.
    pg_conn.execute("UPDATE portfolio_findings SET last_observed_at = %s WHERE id = %s", (now, old))
    assert view.day_sections(zone=ZoneInfo("America/Denver"), now=now)["earlier_total"] == 1


def test_earlier_days_are_collapsed_and_large_day_has_all_pages(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Delivery")
    opened = datetime.now(timezone.utc) - timedelta(days=2)
    for i in range(28):
        finding(pg_conn, org_id, pid, headline=f"Old review {i}", opened=opened)
    text = client.get(f"/orgs/{org_id}/today").text
    assert '<details class="earlier-day">' in text and "28 high or critical" in text
    assert "Set a follow-up" in text and "View all 28 suggestions" in text
    url = f"/orgs/{org_id}/today/earlier?on={opened.date()}"
    assert client.get(url).text.count('class="earlier-tip small"') == 25
    assert client.get(url + "&page=2").text.count('class="earlier-tip small"') == 3
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s AND status = 'open'", (org_id,)).fetchone()["n"] == 28


def test_history_invalid_filters_and_unavailable_org(client, org_id):
    for query in ("start=bad", "start=2026-10-08&end=2026-10-01", "status=bad", "project=bad", "page=0"):
        assert client.get(f"/orgs/{org_id}/today/history?{query}").status_code == 400
    assert client.get(f"/orgs/{org_id}/today/earlier?before=bad").status_code == 400
    assert client.get("/orgs/00000000-0000-0000-0000-000000000000/today/history").status_code == 403


def test_a_recorded_decision_without_outcome_tracking_appears_in_history(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, 'Launch')
    pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, status, outcome_status, decided_at) "
                    "VALUES (%s, %s, 'Move the launch to Dec 20', 'active', 'not_tracked', now())", (org_id, pid))
    text = client.get(f'/orgs/{org_id}/today/history?q=launch+to+dec').text
    assert 'Move the launch to Dec 20' in text and 'Decision recorded' in text
    assert 'Move the launch to Dec 20' not in client.get(f'/orgs/{org_id}/today').text


def test_suggested_next_steps_come_before_review_controls_and_history(client, pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Customer Launch")
    fid = finding(pg_conn, org_id, pid)
    html = client.get(f"/orgs/{org_id}/today/items/finding/{fid}").text
    steps = html.index("Suggested next steps")
    assert steps < html.index("Dispute this")
    assert steps < html.index("The evidence")
