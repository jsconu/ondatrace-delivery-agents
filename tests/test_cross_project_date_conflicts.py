"""PMO-01: dates that already disagree across a timing link are found without any proposal (cross_project._date_conflicts)."""
from datetime import date, timedelta

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.cross_project import (
    refresh_cross_project_findings,
)
from pmo_agents.project_members import set_project_member

TODAY = date(2026, 11, 9)


def _project(conn, org, name, due=None, status="finalized"):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, %s, %s, %s) RETURNING id",
        (org, name, status, due)).fetchone()["id"])


def _link(conn, org, upstream, downstream, kind="dependency", description=None):
    return str(conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id", (org, upstream, downstream, kind, description)).fetchone()["id"])


def _milestone(conn, project_id, name, when, status="planned"):
    conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, %s, %s, %s)",
                 (project_id, name, when, status))


def _findings(conn, org):
    return conn.execute("SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact' "
                        "ORDER BY severity, headline", (org,)).fetchall()


def test_a_downstream_project_due_before_what_it_waits_on_is_flagged_without_a_proposal(pg_conn, org_id):
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=45))
    rel = _link(pg_conn, org_id, api, app, description="Mobile Release needs the Payments API.")
    refresh_cross_project_findings(pg_conn, org_id)

    [finding] = _findings(pg_conn, org_id)
    assert finding["severity"] == "high"
    assert finding["headline"] == "Mobile Release is due before Payments API, which it waits on"
    assert "15 days earlier" in finding["explanation"] and "Mobile Release needs the Payments API" in finding["explanation"]
    assert finding["evidence_refs"][:2] == [
        {"kind": "date_conflict", "project_id": api, "key": "target_completion_date"},
        {"kind": "project_relationship", "relationship_id": rel}]
    assert set(finding["affected_project_ids"]) == {api, app}
    assert not pg_conn.execute("SELECT 1 FROM state_change_proposals WHERE org_id = %s", (org_id,)).fetchone()


def test_only_open_milestones_before_the_upstream_date_make_a_medium_finding(pg_conn, org_id):
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=90))
    _milestone(pg_conn, app, "Beta", TODAY + timedelta(days=30))
    _milestone(pg_conn, app, "Design freeze", TODAY + timedelta(days=10), status="done")    # finished: not a conflict
    _milestone(pg_conn, app, "Launch", TODAY + timedelta(days=80))                          # after the API: fine
    _link(pg_conn, org_id, api, app, kind="sequence")
    refresh_cross_project_findings(pg_conn, org_id)

    [finding] = _findings(pg_conn, org_id)
    assert finding["severity"] == "medium"
    assert finding["headline"] == "Mobile Release has milestones due before Payments API finishes"
    assert "Beta" in finding["explanation"] and "Design freeze" not in finding["explanation"] and "Launch" not in finding["explanation"]


def test_no_finding_when_dates_agree_dates_are_missing_a_side_is_closed_or_the_link_is_not_about_timing(pg_conn, org_id):
    early, late = TODAY + timedelta(days=30), TODAY + timedelta(days=60)
    pairs = [
        (_project(pg_conn, org_id, "A", early), _project(pg_conn, org_id, "B", late), "dependency"),       # in order
        (_project(pg_conn, org_id, "C", None), _project(pg_conn, org_id, "D", early), "dependency"),       # no upstream date
        (_project(pg_conn, org_id, "E", late, "closed"), _project(pg_conn, org_id, "F", early), "dependency"),
        (_project(pg_conn, org_id, "G", late), _project(pg_conn, org_id, "H", early), "shared_resource"),
        (_project(pg_conn, org_id, "I", late), _project(pg_conn, org_id, "J", early), "other"),
    ]
    for upstream, downstream, kind in pairs:
        _link(pg_conn, org_id, upstream, downstream, kind=kind)
    refresh_cross_project_findings(pg_conn, org_id)
    assert _findings(pg_conn, org_id) == []


def test_the_finding_keeps_its_identity_as_dates_move_and_stops_being_supported_once_they_agree(pg_conn, org_id):
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=45))
    _link(pg_conn, org_id, api, app)
    refresh_cross_project_findings(pg_conn, org_id)
    [first] = _findings(pg_conn, org_id)

    pg_conn.execute("UPDATE projects SET target_completion_date = %s WHERE id = %s", (TODAY + timedelta(days=70), api))
    refresh_cross_project_findings(pg_conn, org_id)
    [moved] = _findings(pg_conn, org_id)
    assert moved["id"] == first["id"] and moved["currently_supported"] and "25 days earlier" in moved["explanation"]

    pg_conn.execute("UPDATE projects SET target_completion_date = %s WHERE id = %s", (TODAY + timedelta(days=80), app))
    refresh_cross_project_findings(pg_conn, org_id)
    [settled] = _findings(pg_conn, org_id)
    assert settled["id"] == first["id"] and not settled["currently_supported"]


def test_risk_and_date_findings_on_the_same_link_stay_separate(pg_conn, org_id):
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=45))
    pg_conn.execute("INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, first_detected_date, "
                    "still_open) VALUES (%s, 'vendor', 'Vendor sandbox is late.', 'schedule', 'high', CURRENT_DATE, true)", (api,))
    _link(pg_conn, org_id, api, app)
    refresh_cross_project_findings(pg_conn, org_id)
    refresh_cross_project_findings(pg_conn, org_id)
    kinds = sorted(f["evidence_refs"][0]["kind"] for f in _findings(pg_conn, org_id))
    assert kinds == ["date_conflict", "risk"]


def test_detail_reads_both_dates_live_and_explains_it_is_a_prompt_to_check(pg_conn, org_id, member_id):
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=45))
    _milestone(pg_conn, app, "Beta", TODAY + timedelta(days=30))
    _link(pg_conn, org_id, api, app)
    refresh_cross_project_findings(pg_conn, org_id)
    finding = next(i for i in AttentionView(pg_conn, org_id, member_id).queue() if i["kind"] == "cross_project_impact")

    pg_conn.execute("UPDATE projects SET target_completion_date = %s WHERE id = %s", (TODAY + timedelta(days=50), app))
    detail = AttentionView(pg_conn, org_id, member_id).item("finding", str(finding["id"]))
    dates = next(f for f in detail["facts"] if f["label"] == "Target dates of Payments API and Mobile Release")
    assert str(TODAY + timedelta(days=50)) in dates["text"] and str(TODAY + timedelta(days=60)) in dates["text"]
    assert any("Beta" in f["text"] for f in detail["facts"])
    assert any("prompt to check" in text for text, _ in detail["reasoning"])
    assert not any("can carry over" in text for text, _ in detail["reasoning"])


def test_visibility_follows_the_knock_on_rule_a_pm_on_neither_project_sees_nothing(pg_conn, org_id):
    """Like risk knock-ons, the finding reaches anyone who can see either linked project (the downstream team is who
    needs it); a project manager on neither project never learns it exists."""
    api = _project(pg_conn, org_id, "Payments API", TODAY + timedelta(days=60))
    app = _project(pg_conn, org_id, "Mobile Release", TODAY + timedelta(days=45))
    other = _project(pg_conn, org_id, "Data Migration", TODAY + timedelta(days=90))
    _link(pg_conn, org_id, api, app)
    refresh_cross_project_findings(pg_conn, org_id)
    [finding] = _findings(pg_conn, org_id)

    def manager_of(project_id, email):
        user = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, false)", (user, org_id))
        set_project_member(pg_conn, org_id, project_id, user, "manager")
        return AttentionView.for_member(pg_conn, org_id, user)

    outsider = manager_of(other, "pm-data@example.com")
    assert outsider.item("finding", str(finding["id"])) is None
    assert not any(i["kind"] == "cross_project_impact" for i in outsider.queue())
    assert manager_of(app, "pm-app@example.com").item("finding", str(finding["id"])) is not None
