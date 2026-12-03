"""Human-owned shared follow-through, referencing existing work and Evidence Chains.

No messages are sent and no underlying project work is closed. Acknowledgment
belongs to the recipient; reassignment always requires fresh acknowledgment.
"""
import json
from datetime import datetime, timezone
from uuid import UUID

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.evidence_chain import source_links
from pmo_agents.portfolio_intelligence.item_actions import leads_without_managing
from pmo_agents.source_access import EVERYONE, can_see, evidence_readers, message_readers

OPEN = ('assigned', 'acknowledged', 'blocked')


def _item(conn, org, actor, kind, item_id, *, acting=False):
    item = AttentionView.for_member(conn, org, actor).item(kind, str(item_id))
    if item is None or (acting and leads_without_managing(conn, org, actor, [str(p['id']) for p in item['projects']])):
        raise ValueError('This item is unavailable for that action.')
    return item


def _text(note):
    if not note.strip() or len(note) > 2000:
        raise ValueError('Describe the next step or result in 1–2000 characters.')
    return note.strip()


def _load(conn, org, actor, review_id, *, lock=False):
    row = conn.execute('SELECT * FROM follow_up_reviews WHERE org_id=%s AND id=%s AND coordination_state IS NOT NULL'
                       + (' FOR UPDATE' if lock else ''), (org, str(UUID(review_id)))).fetchone()
    if not row:
        raise ValueError('Shared follow-up is unavailable.')
    _item(conn, org, actor, row['entity_type'], row['entity_id'])
    if not can_see(evidence_readers(conn, org, row['evidence_refs']), actor):
        raise ValueError('Shared follow-up is unavailable.')
    return dict(row)


def _recipient(conn, org, user, row):
    if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id=%s AND user_id=%s', (org, user)).fetchone():
        raise ValueError('Choose a current member who can read the original item.')
    _item(conn, org, user, row['entity_type'], row['entity_id'])
    if not can_see(evidence_readers(conn, org, row['evidence_refs']), user):
        raise ValueError('Choose a current member who can read the supporting evidence.')


def _event(conn, row, actor, action, note, request, payload):
    conn.execute('INSERT INTO shared_follow_up_events(org_id,review_id,actor_user_id,owner_user_id,version,action,note,request_id,payload) '
                 'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)',
                 (row['org_id'], row['id'], actor, row['assigned_to_user_id'], row['coordination_version'],
                  action, note, request, json.dumps(payload)))


def create(conn, org, actor, kind, item_id, owner, due, note, request_id):
    request_id, owner, item_id = str(UUID(request_id)), str(UUID(owner)), str(UUID(item_id))
    note = _text(note)
    if due.tzinfo is None:
        raise ValueError('Choose a review time with a time zone.')
    payload = {'kind': kind, 'item': item_id, 'owner': owner, 'due': due.isoformat(), 'note': note}
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('shared-review:' + org,))
        previous = conn.execute('SELECT id FROM follow_up_reviews WHERE org_id=%s AND requested_by_user_id=%s '
                                'AND coordination_request_id=%s', (org, actor, request_id)).fetchone()
        if previous:
            row = _load(conn, org, actor, str(previous['id']))
            event = conn.execute('SELECT payload FROM shared_follow_up_events WHERE review_id=%s AND version=1', (row['id'],)).fetchone()
            if event['payload'] != payload:
                raise ValueError('This request was already used for a different follow-up.')
            return str(row['id'])
        if due <= datetime.now(timezone.utc):
            raise ValueError('Choose a future review time.')
        item = _item(conn, org, actor, kind, item_id, acting=True)
        links = source_links(conn, org, [(kind, item_id)])[(kind, item_id)]
        refs = [link.ref for link in links]
        if any(r.get('follow_up_review_id') for r in refs):
            raise ValueError('Assign follow-through from the original item.')
        if conn.execute("SELECT 1 FROM follow_up_reviews WHERE org_id=%s AND entity_type=%s AND entity_id=%s "
                        "AND coordination_state IN ('assigned','acknowledged','blocked')", (org,kind,item_id)).fetchone():
            raise ValueError('This item already has active shared follow-through.')
        projects = [str(p['id']) for p in item['projects']]
        values = {'entity_type': kind, 'entity_id': item_id, 'evidence_refs': refs}
        _recipient(conn, org, actor, values)
        _recipient(conn, org, owner, values)
        row = conn.execute('INSERT INTO follow_up_reviews(org_id,project_id,entity_type,entity_id,review_at,reason,evidence_refs,created_by,'
                           'requested_by_user_id,is_personal,context_project_ids,coordination_state,assigned_to_user_id,coordination_version,coordination_request_id) '
                           "VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,false,%s::jsonb,'assigned',%s,1,%s) RETURNING *",
                           (org,projects[0] if projects else None,kind,item_id,due,note,json.dumps(refs),actor,actor,json.dumps(projects),owner,request_id)).fetchone()
        _event(conn, row, actor, 'assigned', note, request_id, payload)
        return str(row['id'])


def change(conn, org, actor, review_id, version, action, note, request_id, *, owner=None, evidence_id=None):
    request_id = str(UUID(request_id))
    owner = str(UUID(owner)) if owner else None
    evidence_id = str(UUID(evidence_id)) if evidence_id else None
    note = _text(note)
    payload = {'action': action, 'note': note, 'owner': owner, 'evidence': evidence_id, 'actor': actor}
    with conn.transaction():
        row = _load(conn, org, actor, review_id, lock=True)
        previous = conn.execute('SELECT payload FROM shared_follow_up_events WHERE review_id=%s AND request_id=%s', (row['id'],request_id)).fetchone()
        if previous:
            if previous['payload'] != payload:
                raise ValueError('This request was already used for a different change.')
            return
        if row['coordination_version'] != version or row['coordination_state'] not in OPEN:
            raise ValueError('This follow-up changed. Reload it before continuing.')
        _item(conn, org, actor, row['entity_type'], row['entity_id'], acting=True)
        mine = str(row['assigned_to_user_id']) == actor
        manager = str(row['requested_by_user_id']) == actor or bool(conn.execute(
            'SELECT is_owner FROM user_orgs WHERE org_id=%s AND user_id=%s', (org,actor)).fetchone()['is_owner'])
        state = row['coordination_state']
        refs = list(row['evidence_refs'])
        if action == 'acknowledge' and mine and state in ('assigned','blocked'):
            state = 'acknowledged'
        elif action == 'block' and mine and state == 'acknowledged':
            state = 'blocked'
        elif action == 'handoff' and (mine or manager) and owner:
            _recipient(conn, org, owner, row)
            if owner == str(row['assigned_to_user_id']):
                raise ValueError('Choose a different owner.')
            row['assigned_to_user_id'], state = owner, 'assigned'
        elif action == 'cancel' and manager:
            state = 'cancelled'
        elif action == 'complete' and mine and state == 'acknowledged' and evidence_id:
            ref = {'inbox_message_id': evidence_id}
            if not can_see(evidence_readers(conn, org, [ref]), actor):
                raise ValueError('Completion evidence is unavailable.')
            refs.append(ref)
            state = 'completed'
        else:
            raise ValueError('That action is unavailable. Completion requires acknowledgment and supporting evidence.')
        row['coordination_version'] += 1
        status = state if state in ('completed','cancelled') else row['status']
        conn.execute('UPDATE follow_up_reviews SET assigned_to_user_id=%s,coordination_state=%s,coordination_version=%s,status=%s,'
                     'evidence_refs=%s::jsonb,completed_at=CASE WHEN %s THEN now() ELSE NULL END WHERE id=%s',
                     (row['assigned_to_user_id'],state,row['coordination_version'],status,json.dumps(refs),state not in OPEN,row['id']))
        _event(conn, row, actor, action, note, request_id, payload)
        # Only the follow-up's own reminder changes; the original work remains open.
        conn.execute('UPDATE portfolio_findings SET evidence_refs=%s::jsonb,status=%s,headline=%s,resolved_at=CASE WHEN %s THEN now() ELSE NULL END '
                     'WHERE org_id=%s AND evidence_refs @> %s::jsonb',
                     (json.dumps([{'follow_up_review_id':str(row['id'])}]+refs), 'resolved' if state=='completed' else 'dismissed' if state=='cancelled' else 'open',
                      {'assigned':'Shared follow-up awaits acknowledgment','acknowledged':'Shared follow-up in progress','blocked':'Shared follow-up is blocked','completed':'Shared follow-through completed','cancelled':'Shared follow-up cancelled'}[state],
                      state not in OPEN,org,json.dumps([{'follow_up_review_id':str(row['id'])}])))


def for_item(conn, org, actor, kind, item_id):
    _item(conn, org, actor, kind, item_id)
    result = []
    for r in conn.execute('SELECT id FROM follow_up_reviews WHERE org_id=%s AND entity_type=%s AND entity_id=%s '
                          'AND coordination_state IS NOT NULL ORDER BY created_at,id', (org,kind,item_id)).fetchall():
        try:
            row = _load(conn, org, actor, str(r['id']))
        except ValueError:
            continue
        owner = conn.execute('SELECT u.email FROM users u JOIN user_orgs m ON m.user_id=u.id WHERE m.org_id=%s AND u.id=%s',
                             (org,row['assigned_to_user_id'])).fetchone()
        row['owner_label'] = owner['email'] if owner else 'Needs a new owner'
        row['orphaned'] = owner is None
        row['overdue'] = row['coordination_state'] in OPEN and row['review_at'] < datetime.now(timezone.utc)
        row['history'] = [dict(e) for e in conn.execute(
            "SELECT e.action,e.note,e.created_at,e.version,CASE WHEN am.user_id IS NOT NULL THEN a.email ELSE 'Former member' END AS actor,"
            "CASE WHEN om.user_id IS NOT NULL THEN o.email ELSE 'Former member' END AS owner "
            'FROM shared_follow_up_events e LEFT JOIN users a ON a.id=e.actor_user_id LEFT JOIN users o ON o.id=e.owner_user_id '
            'LEFT JOIN user_orgs am ON am.org_id=e.org_id AND am.user_id=a.id LEFT JOIN user_orgs om ON om.org_id=e.org_id AND om.user_id=o.id '
            'WHERE e.org_id=%s AND e.review_id=%s ORDER BY e.version', (org,row['id'])).fetchall()]
        result.append(row)
    return result


def completion_sources(conn, org, actor, kind, item_id):
    item = _item(conn, org, actor, kind, item_id)
    projects = [str(p['id']) for p in item['projects']]
    rows = conn.execute("SELECT DISTINCT m.id,m.body,m.author,m.created_at FROM inbox_messages m JOIN project_evidence_links l ON l.inbox_message_id=m.id "
                        "WHERE m.org_id=%s AND l.project_id=ANY(%s::uuid[]) AND m.source_state='current' "
                        "ORDER BY m.created_at DESC,m.id LIMIT 100", (org,projects)).fetchall()
    audiences = message_readers(conn, org, [str(r['id']) for r in rows])
    return [{'id':str(r['id']), 'label':(r['author'] or 'Source') + ': ' + r['body'][:140]}
            for r in rows if can_see(audiences.get(str(r['id']),frozenset()),actor)]


def recipients(conn, org, actor, kind, item_id):
    _item(conn, org, actor, kind, item_id)
    refs = [l.ref for l in source_links(conn, org, [(kind,item_id)])[(kind,item_id)]]
    result = []
    for row in conn.execute('SELECT u.id,u.email FROM users u JOIN user_orgs m ON m.user_id=u.id WHERE m.org_id=%s ORDER BY u.email', (org,)).fetchall():
        try:
            _recipient(conn, org, str(row['id']), {'entity_type':kind,'entity_id':item_id,'evidence_refs':refs})
        except ValueError:
            continue
        result.append(dict(row))
    return result


def promote_due(conn, org, now):
    created = 0
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('portfolio-findings:' + org,))
        rows = conn.execute("SELECT f.*,EXISTS(SELECT 1 FROM user_orgs m WHERE m.org_id=f.org_id AND m.user_id=f.assigned_to_user_id) AS owner_current "
                            "FROM follow_up_reviews f WHERE f.org_id=%s AND coordination_state IN ('assigned','acknowledged','blocked')", (org,)).fetchall()
        for r in rows:
            if r['review_at'] > now and r['owner_current']:
                continue
            marker = [{'follow_up_review_id':str(r['id'])}]
            if conn.execute('SELECT 1 FROM portfolio_findings WHERE org_id=%s AND evidence_refs @> %s::jsonb', (org,json.dumps(marker))).fetchone():
                continue
            conn.execute('INSERT INTO portfolio_findings(org_id,finding_type,severity,headline,explanation,affected_project_ids,evidence_refs,suggested_action,decision_deadline) '
                         "VALUES(%s,'outcome_follow_up','medium',%s,%s,%s::jsonb,%s::jsonb,%s,%s)",
                         (org,'Shared follow-up is due' if r['owner_current'] else 'Shared follow-up needs an owner',r['reason'],
                          json.dumps(r['context_project_ids']),json.dumps(marker+r['evidence_refs']),
                          'Open the original item to review ownership and record follow-through.',r['review_at']))
            created += 1
    return created


def memory(conn, org, viewer, now, project_id=None):
    """Authorized open obligations for bounded reasoning background, never action authority."""
    scope = None
    if viewer is not None:
        from pmo_agents.portfolio_intelligence.longitudinal_memory import _viewer_scope
        scope = _viewer_scope(conn, org, viewer)
        if scope == set():
            return {'items':[], 'count':0}
    entries = []
    for row in conn.execute("SELECT f.*,EXISTS(SELECT 1 FROM user_orgs m WHERE m.org_id=f.org_id AND m.user_id=f.assigned_to_user_id) AS owner_current "
                            "FROM follow_up_reviews f WHERE org_id=%s AND coordination_state IN ('assigned','acknowledged','blocked') "
                            'ORDER BY review_at,id', (org,)).fetchall():
        if project_id and str(project_id) not in row['context_project_ids']:
            continue
        if scope is not None and (not row['context_project_ids'] or not set(row['context_project_ids']) <= scope):
            continue
        if viewer is None:
            table = {'finding':'portfolio_findings','proposal':'state_change_proposals','decision':'decision_records'}.get(row['entity_type'])
            if not table or not conn.execute(f'SELECT 1 FROM {table} WHERE org_id=%s AND id=%s', (org,row['entity_id'])).fetchone():
                continue
            refs = row['evidence_refs'] + [l.ref for l in source_links(conn, org, [(row['entity_type'],str(row['entity_id']))])[(row['entity_type'],str(row['entity_id']))]]
            if evidence_readers(conn, org, refs) is not EVERYONE:
                continue
        else:
            try:
                _load(conn, org, viewer, str(row['id']))
            except ValueError:
                continue
        entries.append({'id':str(row['id']), 'state':row['coordination_state'],
                        'owner_id':str(row['assigned_to_user_id']) if row['owner_current'] else None,
                        'needs_owner':not row['owner_current'], 'review_at':row['review_at'].isoformat(),
                        'overdue':row['review_at'] <= now, 'expected_result':row['reason'][:320]})
    return {'items':entries[:20], 'count':len(entries)}
