"""The address picker draws on org members, project people and the viewer's own email and meetings."""
import json

from pmo_agents import people_directory


def _user(conn, org, email):
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org))
    return user


def _message(conn, org, owner, author, participants):
    conn.execute("INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id, participants) "
                 "VALUES (%s, 'email', %s, 'hello', true, %s, %s)", (org, author, owner, participants))


def test_people_come_from_the_org_and_the_viewers_own_email_and_meetings(pg_conn, org_id):
    viewer = _user(pg_conn, org_id, "viewer@acme.com")
    _user(pg_conn, org_id, "teammate@acme.com")
    _message(pg_conn, org_id, viewer, "Priya Rao <priya@vendor.com>", ["viewer@acme.com", "lee@vendor.com", "noreply@vendor.com"])
    pg_conn.execute("INSERT INTO meeting_records (org_id, source, title, attendees, owner_user_id, is_personal) VALUES (%s, 'zoom', 'Sync', %s::jsonb, %s, true)",
                    (org_id, json.dumps([{"name": "Ana", "email": "ana@client.com"}]), viewer))

    people = {p["email"]: p for p in people_directory.for_finding(pg_conn, org_id, viewer, [], [])}

    assert people["priya@vendor.com"]["name"] == "Priya Rao" and people["priya@vendor.com"]["source"] == "Your email"
    assert people["ana@client.com"]["source"] == "Your meetings"
    assert people["teammate@acme.com"]["source"] == "Your organization"
    assert "lee@vendor.com" in people
    assert "viewer@acme.com" not in people and "noreply@vendor.com" not in people


def test_one_persons_correspondents_are_never_offered_to_someone_else(pg_conn, org_id):
    owner = _user(pg_conn, org_id, "owner@acme.com")
    other = _user(pg_conn, org_id, "other@acme.com")
    _message(pg_conn, org_id, owner, "secret@vendor.com", [])
    assert "secret@vendor.com" not in {p["email"] for p in people_directory.for_finding(pg_conn, org_id, other, [], [])}


def test_project_stakeholders_and_evidence_authors_rank_first_and_start_on_the_invite(pg_conn, org_id):
    viewer = _user(pg_conn, org_id, "viewer@acme.com")
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    pg_conn.execute("INSERT INTO project_stakeholders (project_id, name, contact_info) VALUES (%s, 'Dana', %s::jsonb)",
                    (project, json.dumps({"email": "dana@client.com"})))
    _message(pg_conn, org_id, viewer, "Priya Rao <priya@vendor.com>", [])

    people = people_directory.for_finding(pg_conn, org_id, viewer, [project], [{"author": "Priya Rao"}])

    assert people[0] == {"email": "priya@vendor.com", "name": "Priya Rao", "source": "On this finding", "suggested": True}
    dana = next(p for p in people if p["email"] == "dana@client.com")
    assert dana["source"] == "Project stakeholder" and dana["suggested"] is False
