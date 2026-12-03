"""The Members list, the seat count and the "sent" confirmation agree on what an open invitation is."""
from pmo_agents import invitations
from pmo_agents.billing import seats
from webapp import queries


def test_an_expired_invitation_is_listed_as_expired_but_takes_no_seat_and_confirms_nothing(pg_conn, org_id):
    inviter = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('inviter@example.com', 'x') "
                                  "RETURNING id").fetchone()["id"])
    before = seats.seats_used(pg_conn, org_id)
    invite = queries.create_org_member_invite(pg_conn, org_id, "late@example.com", inviter)
    assert seats.seats_used(pg_conn, org_id) == before + 1
    assert invitations.open_invitation_email(pg_conn, org_id, invite["invite_id"]) == "late@example.com"
    created = pg_conn.execute("SELECT created_at FROM org_member_invites WHERE id = %s", (invite["invite_id"],)).fetchone()["created_at"]
    assert abs((invite["expires_at"] - created) - invitations.LIFETIME).total_seconds() < 60
    pg_conn.execute("UPDATE org_member_invites SET created_at = now() - interval '4 days', expires_at = now() - interval '1 day' "
                    "WHERE id = %s", (invite["invite_id"],))
    listed, = invitations.waiting(pg_conn, org_id)
    assert listed["email"] == "late@example.com" and listed["expired"]
    assert seats.seats_used(pg_conn, org_id) == before
    assert invitations.open_invitation_email(pg_conn, org_id, invite["invite_id"]) is None
    pg_conn.execute("UPDATE org_member_invites SET created_at = now() - interval '12 days', expires_at = now() - interval '9 days' "
                    "WHERE id = %s", (invite["invite_id"],))
    assert invitations.waiting(pg_conn, org_id) == []
