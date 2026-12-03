from pmo_agents.notifications.attention_alerts import alert_key, send_attention_alerts
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.project_members import set_project_member
from pmo_agents.state_change_proposals import create_state_change_proposal


class FakeSender:
    configured = True

    def __init__(self):
        self.sent = []

    def send(self, to_addresses, subject, body):
        self.sent.append((list(to_addresses), subject, body))


def _project(conn, org_id, name):
    return str(
        conn.execute(
            "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
            (org_id, name),
        ).fetchone()["id"]
    )


def _member(conn, org_id, email):
    user_id = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()["id"]
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    return user_id


def _linked_risk(conn, org_id, severity="high"):
    source = _project(conn, org_id, "API Program")
    target = _project(conn, org_id, "Customer Launch")
    conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, "
        "description, confidence) VALUES (%s, %s, %s, 'dependency', 'Launch testing waits on the API.', 1.0)",
        (org_id, source, target),
    )
    conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date, still_open, suggested_action) VALUES (%s, 'api-slip', "
        "'API delivery may slip five days.', 'schedule', %s, CURRENT_DATE, true, 'Confirm the date.')",
        (source, severity),
    )
    return source


def test_new_high_finding_alerts_once_by_email_and_inbox(pg_conn, org_id):
    _member(pg_conn, org_id, "lead@example.com")
    _linked_risk(pg_conn, org_id)
    refresh_cross_project_findings(pg_conn, org_id)
    sender = FakeSender()

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 1, "worse": 0}
    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 0, "worse": 0}

    assert len(sender.sent) == 1
    to, subject, body = sender.sent[0]
    assert to == ["lead@example.com"]
    assert subject == "Needs attention: API Program may affect Customer Launch"
    assert "Next step: Confirm the date." in body
    kinds = [r["kind"] for r in pg_conn.execute("SELECT kind FROM notifications WHERE org_id = %s", (org_id,)).fetchall()]
    assert kinds == ["attention_alert"]


def test_recreated_cross_project_finding_does_not_realert(pg_conn, org_id):
    """cross_project.py resolves and re-inserts findings every cycle, so the same problem gets a new
    id. The alert key follows the evidence, not the id."""
    _member(pg_conn, org_id, "lead@example.com")
    _linked_risk(pg_conn, org_id)
    refresh_cross_project_findings(pg_conn, org_id)
    sender = FakeSender()
    send_attention_alerts(pg_conn, org_id, email_sender=sender)

    refresh_cross_project_findings(pg_conn, org_id)

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 0, "worse": 0}
    assert len(sender.sent) == 1


def test_rising_severity_alerts_again(pg_conn, org_id):
    _member(pg_conn, org_id, "lead@example.com")
    source = _linked_risk(pg_conn, org_id)
    refresh_cross_project_findings(pg_conn, org_id)
    sender = FakeSender()
    send_attention_alerts(pg_conn, org_id, email_sender=sender)

    pg_conn.execute("UPDATE risk_register SET severity = 'critical' WHERE project_id = %s", (source,))
    refresh_cross_project_findings(pg_conn, org_id)

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 0, "worse": 1}
    assert sender.sent[-1][1].startswith("Now more serious: ")


def test_medium_findings_do_not_alert(pg_conn, org_id):
    _linked_risk(pg_conn, org_id, severity="medium")
    refresh_cross_project_findings(pg_conn, org_id)
    sender = FakeSender()

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 0, "worse": 0}
    assert sender.sent == []


def test_alert_key_ignores_id_and_ref_order():
    a = {"id": "1", "finding_type": "cross_project_impact", "evidence_refs": [{"kind": "risk", "key": "k"}, {"kind": "project_relationship", "relationship_id": "r"}]}
    b = {"id": "2", "finding_type": "cross_project_impact", "evidence_refs": [{"kind": "project_relationship", "relationship_id": "r"}, {"kind": "risk", "key": "k"}]}
    assert alert_key(a) == alert_key(b)


def _conflict_on_personal_email(conn, org_id, owner_id):
    """A high-severity conflict where one side comes from owner_id's connected mailbox."""
    connection_id = conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id",
        (owner_id,),
    ).fetchone()["id"]
    personal = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, is_personal, owner_user_id) "
        "VALUES (%s, 'google_email', 'ceo@example.com', 'Move launch to 2026-10-19.', 'ext-1', %s, true, %s) RETURNING id",
        (org_id, str(connection_id), owner_id),
    ).fetchone()["id"]
    shared = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) "
        "VALUES (%s, 'meeting_transcript', 'Readiness meeting', 'Still planning 2026-10-12.') RETURNING id",
        (org_id,),
    ).fetchone()["id"]
    project_id = _project(conn, org_id, "Board Launch")
    for value, message_id in (("2026-10-19", personal), ("2026-10-12", shared)):
        create_state_change_proposal(
            conn, org_id=org_id, project_id=project_id, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="Named a date.",
            evidence_refs=[{"source": "x", "message_id": str(message_id)}], confidence=0.9,
        )
    detect_proposal_contradictions(conn, org_id)
    promote_open_contradictions_to_attention(conn, org_id)
    conn.execute(
        "UPDATE portfolio_findings SET severity = 'high' WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    )


def test_finding_on_a_personal_email_alerts_only_the_people_who_can_read_it(pg_conn, org_id):
    owner = _member(pg_conn, org_id, "owner@example.com")
    _member(pg_conn, org_id, "teammate@example.com")
    _conflict_on_personal_email(pg_conn, org_id, owner)
    sender = FakeSender()

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 1, "worse": 0}

    [(to, subject, _)] = sender.sent
    assert to == ["owner@example.com"]
    assert subject.startswith("Needs attention: ")
    shared = pg_conn.execute(
        "SELECT count(*) AS n FROM notifications WHERE org_id = %s AND kind = 'attention_alert'", (org_id,)
    ).fetchone()["n"]
    assert shared == 0


def test_finding_nobody_can_read_is_recorded_but_not_sent(pg_conn, org_id):
    outsider = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('former@example.com', 'x') RETURNING id"
    ).fetchone()["id"]
    _member(pg_conn, org_id, "teammate@example.com")
    # Infer while the source owner is authorized, then exercise an existing finding after their
    # membership is removed. Current inference correctly refuses a never-authorized source.
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (outsider, org_id))
    _conflict_on_personal_email(pg_conn, org_id, outsider)
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (outsider, org_id))
    sender = FakeSender()

    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 1, "worse": 0}
    assert sender.sent == []
    assert send_attention_alerts(pg_conn, org_id, email_sender=sender) == {"new": 0, "worse": 0}


def test_never_authorized_personal_source_does_not_create_a_finding(pg_conn, org_id):
    outsider = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('nonmember@example.com', 'x') RETURNING id"
    ).fetchone()["id"]
    _conflict_on_personal_email(pg_conn, org_id, outsider)
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s", (org_id,),
    ).fetchone()["n"] == 0


def test_alert_skips_a_project_manager_who_could_not_open_it(pg_conn, org_id):
    # A project manager without Portfolio access sees only their own projects, so the finding's page
    # would be closed to them: they aren't emailed, and it stays out of the shared inbox everyone sees.
    lead = _member(pg_conn, org_id, "lead@example.com")
    outsider = _member(pg_conn, org_id, "outsider@example.com")
    source = _linked_risk(pg_conn, org_id)
    unrelated = _project(pg_conn, org_id, "Payroll")
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = ANY(%s::uuid[])", ([str(lead), str(outsider)],),
    )
    set_project_member(pg_conn, org_id, source, lead, "manager")
    set_project_member(pg_conn, org_id, unrelated, outsider, "manager")
    refresh_cross_project_findings(pg_conn, org_id)
    sender = FakeSender()

    send_attention_alerts(pg_conn, org_id, email_sender=sender)

    [(to, _, _)] = sender.sent
    assert to == ["lead@example.com"]
    assert pg_conn.execute("SELECT count(*) AS n FROM notifications WHERE org_id = %s", (org_id,)).fetchone()["n"] == 0
