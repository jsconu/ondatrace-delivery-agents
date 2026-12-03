"""Quote-backed extraction memory shared with portfolio reasoning, without another call."""
import hashlib
import json

KINDS = ('dependency', 'commitment', 'assignment', 'date', 'change')


def body_hash(body):
    return hashlib.sha256((body or '').encode()).hexdigest()


def record(conn, *, org_id, project_id, message_id, kind, quote):
    from pmo_agents.evidence_extraction.tools import normalize_text
    from pmo_agents.source_access import message_readers, EVERYONE
    if kind not in KINDS or not isinstance(quote, str) or not 3 <= len(quote.strip()) <= 300:
        return {'error': 'Use a supported kind and a complete source quote of 3–300 characters.'}
    row = conn.execute('SELECT body,source_state,access_mode FROM inbox_messages WHERE org_id=%s AND id=%s',
                       (org_id, message_id)).fetchone()
    project = conn.execute('SELECT 1 FROM projects WHERE org_id=%s AND id=%s', (org_id, project_id)).fetchone()
    if not row or not project or row['source_state'] != 'current' or row['access_mode'] == 'revoked':
        return {'error': 'The source/project is no longer current in this organization.'}
    if normalize_text(quote) not in normalize_text(row['body']):
        return {'error': 'The complete quote must occur in the current source.'}
    readers = message_readers(conn, org_id, [str(message_id)]).get(str(message_id), frozenset())
    audiences = ['org'] if readers is EVERYONE else sorted(readers)
    key = 'source:' + body_hash(json.dumps([str(message_id), kind, normalize_text(quote)]))
    refs = [{'inbox_message_id': str(message_id), 'excerpt': quote.strip(),
             'source_body_hash': body_hash(row['body']), 'extracted_fact': True}]
    written = 0
    for audience in audiences:
        corrected = conn.execute("SELECT 1 FROM portfolio_facts WHERE org_id=%s AND audience=%s AND fact_key=%s "
                                 "AND status='retired' AND (retired_reason IS NULL OR retired_reason NOT IN ('source changed','source withdrawn')) LIMIT 1",
                                 (org_id,audience,key)).fetchone()
        if corrected:
            continue  # A durable correction wins even when retirement timestamps tie.
        previous = conn.execute("SELECT id,status,project_ids,retired_reason,evidence_refs FROM portfolio_facts WHERE org_id=%s AND audience=%s AND fact_key=%s ORDER BY (status='active') DESC, first_noted_at DESC,id LIMIT 1",
                                (org_id, audience, key)).fetchone()
        if previous:
            if previous['status'] == 'retired':
                # A fresh extraction of a still-present quote may replace obsolete
                # source-version support. Keep the old retirement in the audit trail.
                # Explicit corrections and unknown retirements remain blocked.
                old_versions = {r.get('source_body_hash') for r in previous['evidence_refs']
                                if isinstance(r, dict) and r.get('source_body_hash')}
                if previous['retired_reason'] not in ('source changed','source withdrawn') or (previous['retired_reason'] == 'source changed' and body_hash(row['body']) in old_versions):
                    continue
                previous = None
        if previous:
            project_json = json.dumps([str(project_id)])
            conn.execute('UPDATE portfolio_facts SET project_ids=(SELECT jsonb_agg(DISTINCT value ORDER BY value) '
                         'FROM jsonb_array_elements(project_ids || %s::jsonb)) WHERE id=%s AND NOT project_ids @> %s::jsonb',
                         (project_json, previous['id'], project_json))
        else:
            conn.execute('INSERT INTO portfolio_facts(org_id,audience,fact_key,kind,statement,project_ids,evidence_refs) '
                         'VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb) ON CONFLICT DO NOTHING',
                         (org_id, audience, key, kind, quote.strip(), json.dumps([str(project_id)]), json.dumps(refs)))
        written += 1
    return {'fact_key': key, 'audiences_written': written}
