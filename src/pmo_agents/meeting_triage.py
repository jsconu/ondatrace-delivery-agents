"""Customer-assistant review of consented, retained meeting transcripts.

Only explicit source-wide submission discards raw text. This path requires server AI
OFF, so it cannot compete with the native model-funded Meeting Agent in one release.
"""
import hashlib
import json

from pmo_agents import assistant_triage as base
from pmo_agents.config import settings
from pmo_agents.meeting_source_versions import MEETING_REVISION_SQL as REVISION
from pmo_agents.source_access import can_see, meeting_readers
from pmo_agents.state_change_proposals import create_state_change_proposal

# Unowned non-manual legacy records cannot establish source-native ownership. Do not
# expose their raw transcripts through this new reader. Personal Sources never widen.
READABLE = """m.org_id=%(org)s AND
    EXISTS (SELECT 1 FROM user_orgs r WHERE r.org_id=m.org_id AND r.user_id=%(viewer)s)
    AND (m.owner_user_id=%(viewer)s OR
         (NOT m.is_personal AND m.owner_user_id IS NULL AND m.source IN ('manual','upload')))"""
OPEN = "m.status IN ('queued','needs_attribution') AND m.transcript_text IS NOT NULL"
JOIN = f"""LEFT JOIN assistant_meeting_triage_entries e ON e.org_id=m.org_id AND e.meeting_id=m.id
    AND e.source_revision={REVISION}
    LEFT JOIN assistant_triage_batches b ON b.org_id=e.org_id AND b.id=e.batch_id"""


def _org(conn, org, member):
    base._member(conn, org, member)
    row = conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id=%s FOR SHARE", (org,)).fetchone()
    return bool(row and row['meeting_analysis_enabled'])


def _gate(consent):
    if not consent:
        raise PermissionError("The Owner must enable meeting analysis before transcript triage.")
    if settings.server_ai_enabled:
        raise ValueError("Customer-assistant meeting triage requires SERVER_AI_ENABLED=false on web and worker.")


def _can_read(conn, org, member, row):
    # Match the candidate/count boundary, including ambiguous unowned legacy imports.
    if row['owner_user_id'] is None and (row['is_personal'] or row['source'] not in ('manual','upload')):
        return False
    return can_see(meeting_readers(conn, org, [str(row['message_id'])]).get(str(row['message_id']), frozenset()), member)


def status(conn, org, member, *, now):
    consent = conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id=%s", (org,)).fetchone()
    enabled = bool(consent and consent['meeting_analysis_enabled'])
    row = conn.execute(f"""SELECT
        count(*) FILTER (WHERE e.submitted_at IS NULL AND {OPEN}) AS pending,
        min(m.created_at) FILTER (WHERE e.submitted_at IS NULL AND {OPEN}) AS oldest_pending_at,
        count(*) FILTER (WHERE e.submitted_at IS NULL AND {OPEN} AND b.expires_at>%(now)s) AS leased,
        count(*) FILTER (WHERE e.submitted_at IS NULL AND {OPEN} AND length(m.transcript_text)>%(max)s) AS oversized,
        count(*) FILTER (WHERE e.submitted_at IS NULL AND {OPEN} AND length(m.transcript_text)>%(chunk)s
            AND length(m.transcript_text)<=%(max)s) AS chunked,
        max(e.submitted_at) AS last_completed_at
        FROM meeting_records m {JOIN} WHERE {READABLE} AND %(enabled)s""",
        {'org':org,'viewer':member,'now':now,'max':base.MAX_SOURCE,'chunk':base.MAX_BODY,'enabled':enabled}).fetchone()
    return {**dict(row), 'consent_enabled':enabled, 'claim_available':enabled and not settings.server_ai_enabled}


def is_lease(conn, org, lease):
    return bool(conn.execute("SELECT 1 FROM assistant_meeting_triage_entries WHERE org_id=%s AND id=%s", (org, lease)).fetchone())


def _batch_result(conn, org, member, batch, now):
    rows = conn.execute(f"""SELECT m.*,m.id AS message_id,m.transcript_text AS body,NULL::text AS author,
        e.id AS lease_id,e.source_revision,e.submitted_at,e.result,{REVISION} AS current_revision
        FROM assistant_meeting_triage_entries e JOIN meeting_records m ON m.org_id=e.org_id AND m.id=e.meeting_id
        WHERE e.org_id=%s AND e.batch_id=%s ORDER BY m.created_at,m.id""", (org,batch['id'])).fetchall()
    active, items = batch['expires_at']>now, []
    for row in rows:
        if row['source_revision'] != row['current_revision'] or not _can_read(conn,org,member,row):
            continue
        if row['submitted_at'] is not None:
            # Raw text has been discarded; a retry returns the durable receipt, never a copy.
            items.append({'lease_id':str(row['lease_id']),'source_kind':'meeting','meeting_id':str(row['message_id']),
                'source_revision':row['source_revision'],'submitted':True,'result':row['result'],'quoted_source_data':None})
        elif active and row['status'] in ('queued','needs_attribution') and row['body'] is not None:
            items.append({**base._deliver_chunk(conn,org,row['lease_id'],row,0,source_kind='meeting'),
                          'submitted':False,'result':None})
    return {'batch_id':str(batch['id']),'source_kind':'meeting','expires_at':batch['expires_at'],
            'expired':not active,'items':items,'note':base.NOTE}


def claim(conn, org, member, request_id, limit=3, *, now=None):
    request_id, now = base._uuid(request_id), base._time(now)
    if type(limit) is not int or not 1<=limit<=5:
        raise ValueError('Request 1–5 updates at a time.')
    with conn.transaction():
        _gate(_org(conn,org,member))
        new = conn.execute("""INSERT INTO assistant_triage_batches
            (org_id,member_id,request_id,batch_limit,source_kind,created_at,expires_at)
            VALUES (%s,%s,%s,%s,'meeting',%s,%s) ON CONFLICT(org_id,member_id,request_id) DO NOTHING RETURNING id""",
            (org,member,request_id,limit,now,now+base.LEASE_TIME)).fetchone()
        batch = conn.execute("SELECT * FROM assistant_triage_batches WHERE org_id=%s AND member_id=%s AND request_id=%s FOR UPDATE",
                             (org,member,request_id)).fetchone()
        if batch['batch_limit'] != limit or batch['source_kind'] != 'meeting':
            raise ValueError('Reuse the same batch limit and source kind when retrying this request ID.')
        if new:
            rows = conn.execute(f"""SELECT m.id,{REVISION} AS revision FROM meeting_records m {JOIN}
                WHERE {READABLE} AND {OPEN} AND length(m.transcript_text)<=%(max)s
                AND e.submitted_at IS NULL AND (e.id IS NULL OR b.expires_at<=%(now)s)
                ORDER BY m.created_at,m.id LIMIT %(limit)s FOR UPDATE OF m SKIP LOCKED""",
                {'org':org,'viewer':member,'now':now,'max':base.MAX_SOURCE,'limit':limit}).fetchall()
            for row in rows:
                conn.execute("""INSERT INTO assistant_meeting_triage_entries(org_id,meeting_id,source_revision,batch_id)
                    VALUES (%s,%s,%s,%s) ON CONFLICT(org_id,meeting_id,source_revision)
                    DO UPDATE SET id=gen_random_uuid(),batch_id=EXCLUDED.batch_id,delivered_chunks='{}'
                    WHERE assistant_meeting_triage_entries.submitted_at IS NULL""", (org,row['id'],row['revision'],batch['id']))
        return _batch_result(conn,org,member,batch,now)


def _lease(conn, org, member, lease, revision):
    consent = _org(conn,org,member)
    batch = conn.execute("""SELECT b.* FROM assistant_triage_batches b JOIN assistant_meeting_triage_entries e
        ON e.batch_id=b.id AND e.org_id=b.org_id WHERE e.org_id=%s AND e.id=%s AND b.member_id=%s FOR UPDATE OF b""",
        (org,lease,member)).fetchone()
    if batch is None:
        raise ValueError('This source lease is unavailable.')
    row = conn.execute(f"""SELECT m.*,m.id AS message_id,m.transcript_text AS body,NULL::text AS author,
        e.source_revision,e.submission_id,e.submission_hash,e.submitted_at,e.result,e.delivered_chunks,
        {REVISION} AS current_revision FROM assistant_meeting_triage_entries e JOIN meeting_records m
        ON m.id=e.meeting_id AND m.org_id=e.org_id WHERE e.org_id=%s AND e.id=%s FOR UPDATE OF m,e""", (org,lease)).fetchone()
    if row is None or not _can_read(conn,org,member,row):
        raise ValueError('This source lease is unavailable.')
    if revision != row['source_revision'] or revision != row['current_revision']:
        raise ValueError('The source changed. Claim its current version before submitting.')
    if row['submitted_at'] is None:
        _gate(consent)
        if row['status'] not in ('queued','needs_attribution') or row['body'] is None:
            raise ValueError('This transcript is no longer available for triage.')
    return batch,row


def read_chunk(conn, org, member, lease, revision, index, *, now=None):
    now = base._time(now)
    with conn.transaction():
        batch,row = _lease(conn,org,member,lease,revision)
        if row['submitted_at'] is not None:
            raise ValueError('This meeting was triaged and its raw transcript was discarded. Read the saved proposals.')
        if batch['expires_at']<=now:
            raise ValueError('The lease expired. Claim a new batch before reading more chunks.')
        return {**base._deliver_chunk(conn,org,lease,row,index,source_kind='meeting'),'note':base.NOTE}


def submit(conn, org, member, lease, request_id, revision, outcome, reason, proposals=None, *, now=None):
    now, reason = base._time(now), base._text(reason,'Disposition reason',2000)
    proposals = [] if proposals is None else proposals
    if not isinstance(proposals,list) or len(proposals)>base.MAX_PROPOSALS:
        raise ValueError('Submit at most five proposals per source.')
    if outcome not in {'proposals','no_supported_change'} or bool(proposals)!=(outcome=='proposals'):
        raise ValueError('Use proposals with 1–5 changes, or no_supported_change with none.')
    payload = hashlib.sha256(json.dumps([revision,outcome,reason,proposals],sort_keys=True).encode()).hexdigest()
    with conn.transaction():
        batch,row = _lease(conn,org,member,lease,revision)
        if row['submitted_at'] is not None:
            if str(row['submission_id'])!=request_id or row['submission_hash']!=payload:
                raise ValueError('This source already has a different submitted result.')
            return row['result']
        if batch['expires_at']<=now:
            raise ValueError('The lease expired. Claim a new batch before submitting.')
        if not set(range(base._chunk_count(row['body']))).issubset(row['delivered_chunks']):
            raise ValueError('Fetch every source chunk before submitting a whole-source result.')
        prepared = [base._proposal(conn,org,p,row) for p in proposals]
        fields = [(p['target_type'],p['target_id'],p['field_name']) for p in prepared]
        if len(set(fields))!=len(fields):
            raise ValueError('Reconcile overlapping or conflicting changes into one proposal per target field.')
        ids = []
        for p in prepared:
            quote = p.pop('quote')
            ids.append(create_state_change_proposal(conn,org_id=org,**p,
                evidence_refs=[{'meeting_id':str(row['message_id']),'meeting_source_revision':revision,'excerpt':quote}],
                proposed_by=f'assistant_triage:{member}'))
        result = {'triaged':True,'source_kind':'meeting','lease_id':lease,'meeting_id':str(row['message_id']),
            'proposal_ids':ids,'outcome':outcome,'transcript_discarded':True,
            'note':'Saved for human review. Raw transcript discarded; no project value was changed or approved.'}
        conn.execute("""UPDATE assistant_meeting_triage_entries SET submission_id=%s,submission_hash=%s,submitted_at=%s,
            disposition_reason=%s,result=%s::jsonb WHERE org_id=%s AND id=%s""", (request_id,payload,now,reason,json.dumps(result),org,lease))
        conn.execute("""UPDATE meeting_records SET status='processed',transcript_text=NULL,processed_at=%s,proposals_created=%s
            WHERE org_id=%s AND id=%s""", (now,len(ids),org,row['message_id']))
        return result
