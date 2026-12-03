"""Small, typed authentication audit trail. Never accepts arbitrary metadata or source content.

Use in the same transaction as successful account changes. Failure routes which return a response
commit too. This is not a resource-access/disclosure audit and does not log exceptions from requests
that roll back. Database triggers guard normal updates/deletes; a privileged DBA can alter them.
"""
from uuid import UUID

LABELS = {
    'sign_in_succeeded': 'Signed in',
    'sign_in_failed': 'Unsuccessful sign-in attempt',
    'session_revoked': 'Signed out',
    'sessions_revoked': 'Existing sessions ended',
    'password_reset_requested': 'Password reset requested',
    'password_reset_completed': 'Password reset completed',
    'password_changed': 'Password changed',
    'mfa_enabled': 'Two-factor login turned on',
    'mfa_disabled': 'Two-factor login turned off',
    'mfa_recovery_codes_rotated': 'Recovery codes replaced',
    'mfa_failed': 'Unsuccessful two-factor check',
}


def record(conn, event_type: str, *, subject_user_id=None, actor_user_id=None, affected_count=None):
    if event_type not in LABELS:
        raise ValueError('unknown security event type')
    subject = str(UUID(str(subject_user_id))) if subject_user_id is not None else None
    actor = str(UUID(str(actor_user_id))) if actor_user_id is not None else None
    if affected_count is not None and (type(affected_count) is not int or not 0 <= affected_count <= 1_000_000):
        raise ValueError('invalid affected count')
    conn.execute('INSERT INTO security_events (event_type,subject_user_id,actor_user_id,affected_count) VALUES (%s,%s,%s,%s)',
                 (event_type, subject, actor, affected_count))


def recent_for_user(conn, user_id: str, limit=20):
    """Called only with the authenticated user's ID, never a user-supplied account parameter."""
    user_id = str(UUID(str(user_id)))
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('invalid history limit')
    return [{'occurred_at': r['occurred_at'], 'label': LABELS[r['event_type']]} for r in conn.execute(
        'SELECT occurred_at,event_type FROM security_events WHERE subject_user_id=%s ORDER BY occurred_at DESC,id DESC LIMIT %s',
        (user_id, limit)).fetchall()]
