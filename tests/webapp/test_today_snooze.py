"""Today for pilots: snoozing an item off your own Today, how long items have been open, and report
reasons that say what to adjust (migration 106)."""

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from tests.test_attention_calibration import findings


def _keys(view):
    return {(i["detail_type"], str(i["id"])) for i in view.queue(limit=50)}


def test_snoozing_takes_an_item_off_only_your_today_until_it_comes_back(client, pg_conn, org_id, test_user, member_id):
    kept, snoozed = findings(pg_conn, org_id, 2)

    done = client.post(f"/orgs/{org_id}/attention/finding/{snoozed}/snooze", data={"days": "3"}, follow_redirects=False)
    assert done.status_code == 303 and "Snoozed%20until" in done.headers["location"]

    mine = AttentionView(pg_conn, org_id, test_user["id"])
    assert _keys(mine) == {("finding", kept)} and mine.count() == 1
    other = AttentionView(pg_conn, org_id, member_id)
    assert ("finding", snoozed) in _keys(other) and other.count() == 2  # everyone else still sees it

    today = client.get(f"/orgs/{org_id}/today").text
    assert "Snoozed by you (1)" in today and f"/today/items/finding/{snoozed}" in today
    assert "Snoozed until" in client.get(f"/orgs/{org_id}/today/items/finding/{snoozed}").text

    pg_conn.execute("UPDATE attention_snoozes SET snoozed_until = now() - interval '1 minute'")
    assert ("finding", snoozed) in _keys(AttentionView(pg_conn, org_id, test_user["id"]))  # back on its own


def test_bringing_an_item_back_early(client, pg_conn, org_id, test_user):
    (fid,) = findings(pg_conn, org_id, 1)
    client.post(f"/orgs/{org_id}/attention/finding/{fid}/snooze", data={"days": "7"})
    back = client.post(f"/orgs/{org_id}/attention/finding/{fid}/unsnooze", data={"back": "today"}, follow_redirects=False)
    assert back.headers["location"] == f"/orgs/{org_id}/today"
    assert ("finding", fid) in _keys(AttentionView(pg_conn, org_id, test_user["id"]))


def test_critical_items_and_odd_lengths_cant_be_snoozed(client, pg_conn, org_id):
    critical, other = findings(pg_conn, org_id, 2)
    pg_conn.execute("UPDATE portfolio_findings SET severity = 'critical' WHERE id = %s", (critical,))
    assert client.post(f"/orgs/{org_id}/attention/finding/{critical}/snooze", data={"days": "1"}).status_code == 400
    assert "Critical items can" in client.get(f"/orgs/{org_id}/today/items/finding/{critical}").text
    assert client.post(f"/orgs/{org_id}/attention/finding/{other}/snooze", data={"days": "30"}).status_code == 400
    assert not pg_conn.execute("SELECT 1 FROM attention_snoozes").fetchone()


def test_an_item_open_for_days_says_so(client, pg_conn, org_id):
    old, new = findings(pg_conn, org_id, 2)
    pg_conn.execute("UPDATE portfolio_findings SET first_observed_at = now() - interval '6 days 1 hour', "
                    "last_observed_at = now() WHERE id = %s", (old,))
    page = client.get(f"/orgs/{org_id}/today").text
    assert page.count("open 6 days") == 1 and "open 0 days" not in page


def test_reports_can_say_what_to_adjust(client, pg_conn, org_id):
    (fid,) = findings(pg_conn, org_id, 1)
    page = client.get(f"/orgs/{org_id}/today/items/finding/{fid}").text
    assert "It&#39;s about the wrong project" in page and "It&#39;s right, but not a priority" in page
    for reason in ("wrong_project", "already_handled", "not_a_priority"):
        sent = client.post(f"/orgs/{org_id}/attention/finding/{fid}/feedback", data={"reason": reason},
                           follow_redirects=False)
        assert sent.status_code == 303, reason
    reasons = {r["reason"] for r in pg_conn.execute("SELECT reason FROM result_feedback").fetchall()}
    assert reasons == {"wrong_project", "already_handled", "not_a_priority"}
