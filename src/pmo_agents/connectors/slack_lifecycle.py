"""Slack source revisions: retire old evidence without changing approved project state.

Both imports and events lock the connector before writing. A pull started before an event can
therefore neither resurrect a deleted source nor overwrite the event's newer revision. An edit
gets a new inbox identity with the same effective access controls; old evidence stays retired.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import re


def revision(value) -> Decimal | None:
    # Slack timestamps are decimal strings. Never compare them as floats or accept JSON numbers.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,14}\.[0-9]{1,6}', value):
        return None
    return Decimal(value)


def _lock_connector(conn, org_id, connector_id):
    return conn.execute(
        "SELECT id, project_id, category FROM org_connectors WHERE org_id = %s AND id = %s "
        "AND enabled AND connector_type IN ('slack_signal', 'slack_comms') FOR UPDATE",
        (org_id, connector_id),
    ).fetchone()


def allow_import(conn, org_id, connector_id, message) -> bool:
    """Called in the importing transaction, before its source insert."""
    if _lock_connector(conn, org_id, connector_id) is None:
        return False
    latest = conn.execute(
        'SELECT kind, revision FROM slack_message_mutations WHERE org_connector_id = %s AND external_id = %s',
        (connector_id, message.external_id),
    ).fetchone()
    if latest is None:
        return True
    if latest['kind'] == 'deleted':
        return False
    observed = revision(message.source_revision or message.external_id)
    return observed is not None and observed >= latest['revision']


def apply_message_mutation(conn, org_id, connector_id, event) -> bool:
    """Apply one signed edit/delete to an already connected source. Replays are no-ops.

    Unknown edited messages are not ingested inline: the next history pull may import them only
    if it carries this revision or a newer one. Unknown deletions still establish a tombstone.
    No action, approved task, risk resolution or human decision is changed here.
    """
    kind = {'message_changed': 'edited', 'message_deleted': 'deleted'}.get(event.get('subtype'))
    message = event.get('message') or {}
    if not isinstance(message, dict):
        return False
    edited = message.get('edited') or {}
    if not isinstance(edited, dict):
        return False
    external_id = event.get('deleted_ts') if kind == 'deleted' else message.get('ts')
    version = revision((edited.get('ts') if kind == 'edited' else None) or event.get('event_ts') or event.get('ts'))
    if kind is None or revision(external_id) is None or version is None:
        return False
    if kind == 'edited' and not isinstance(message.get('text'), str):
        return False
    with conn.transaction():
        connector = _lock_connector(conn, org_id, connector_id)
        if connector is None:
            return False
        latest = conn.execute(
            'SELECT kind, revision FROM slack_message_mutations WHERE org_connector_id = %s AND external_id = %s',
            (connector_id, external_id),
        ).fetchone()
        if latest and (latest['kind'] == 'deleted' or latest['revision'] >= version):
            return False
        conn.execute(
            'INSERT INTO slack_message_mutations (org_connector_id, external_id, revision, kind) '
            'VALUES (%s, %s, %s, %s) ON CONFLICT (org_connector_id, external_id) DO UPDATE '
            'SET revision = EXCLUDED.revision, kind = EXCLUDED.kind, observed_at = now()',
            (connector_id, external_id, version, kind),
        )
        if connector['category'] == 'signal':
            _mutate_signal(conn, org_id, connector_id, external_id, kind, message)
        elif connector['category'] == 'comms':
            _mutate_comm(conn, connector['project_id'], connector_id, external_id, kind, message, version)
        return True


def _mutate_signal(conn, org_id, connector_id, external_id, kind, message):
    prior = conn.execute(
        'SELECT * FROM inbox_messages WHERE org_id = %s AND external_source = %s AND external_id = %s FOR UPDATE',
        (org_id, connector_id, external_id),
    ).fetchone()
    if prior is None:
        return
    if kind == 'deleted':
        conn.execute("UPDATE inbox_messages SET source_state = 'deleted' WHERE id = %s", (prior['id'],))
        _retire_claims(conn, org_id, prior['id'])
        return
    # Slack also emits metadata-only message_changed events. Do not discard valid interpretations
    # or re-bill classification when the source text and author are unchanged.
    author = message.get('user') if isinstance(message.get('user'), str) else prior['author']
    if prior['body'] == message['text'] and prior['author'] == author:
        return
    conn.execute("UPDATE inbox_messages SET source_state = 'superseded', external_id = NULL WHERE id = %s", (prior['id'],))
    _retire_claims(conn, org_id, prior['id'])
    fresh = conn.execute(
        'INSERT INTO inbox_messages (org_id, source, author, body, occurred_at, external_id, external_source, '
        'source_reliability, freshness_expires_at, actor_role, authority_scope, direct_observation, '
        'is_personal, owner_user_id, source_url, access_mode) '
        'SELECT org_id, source, %s, %s, occurred_at, %s, external_source, source_reliability, '
        'freshness_expires_at, actor_role, authority_scope, direct_observation, is_personal, owner_user_id, '
        'source_url, access_mode FROM inbox_messages WHERE id = %s RETURNING id',
        (author, message['text'], external_id, prior['id']),
    ).fetchone()
    conn.execute(
        'INSERT INTO source_access_grants (org_id, message_id, user_id) '
        'SELECT g.org_id, %s, g.user_id FROM source_access_grants g '
        'JOIN user_orgs uo ON uo.org_id = g.org_id AND uo.user_id = g.user_id '
        'WHERE g.org_id = %s AND g.message_id = %s',
        (fresh['id'], org_id, prior['id']),
    )


def _retire_claims(conn, org_id, message_id):
    # Interpretations stop driving new contradictions; their history and approved decisions stay.
    conn.execute(
        'UPDATE evidence_claims SET active = false WHERE org_id = %s AND '
        '(evidence_refs @> %s::jsonb OR evidence_refs @> %s::jsonb)',
        (org_id, json.dumps([{'message_id': str(message_id)}]),
         json.dumps([{'inbox_message_id': str(message_id)}])),
    )


def _mutate_comm(conn, project_id, connector_id, external_id, kind, message, version):
    prior = conn.execute(
        'SELECT * FROM comms_log WHERE project_id = %s AND external_source = %s AND external_id = %s FOR UPDATE',
        (project_id, connector_id, external_id),
    ).fetchone()
    if prior is None:
        return
    if kind == 'deleted':
        conn.execute("UPDATE comms_log SET source_state = 'deleted' WHERE id = %s", (prior['id'],))
        return
    author = message.get('user') if isinstance(message.get('user'), str) else prior['author']
    if prior['body'] == message['text'] and prior['author'] == author:
        return
    conn.execute("UPDATE comms_log SET source_state = 'superseded', external_id = NULL WHERE id = %s", (prior['id'],))
    conn.execute(
        'INSERT INTO comms_log (project_id, source, author, body, external_id, external_source, created_at) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s)',
        (project_id, prior['source'], author, message['text'], external_id, connector_id,
         datetime.fromtimestamp(float(version), timezone.utc)),
    )
