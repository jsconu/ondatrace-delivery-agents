"""Review current inferred facts and their recorded revisions using existing scope rules."""
import json
from datetime import date
from uuid import UUID
from uuid import uuid4

from pmo_agents.fact_history import read_history
from pmo_agents.portfolio_intelligence.longitudinal_memory import _viewer_scope
from pmo_agents.source_access import can_see, evidence_readers, message_readers


def visible_facts(conn, org, viewer, project_id=None, *, after=None, limit=25):
    scope = _viewer_scope(conn,org,viewer)
    if scope == set() or (project_id and scope is not None and project_id not in scope):
        return {'items':[], 'next':None}
    after = str(UUID(after)) if after else None
    result = []
    with conn.cursor(name='memory_facts_' + uuid4().hex) as cursor:
        cursor.execute("SELECT id,project_ids FROM portfolio_facts WHERE org_id=%s AND audience IN ('org',%s) "
                       'AND (%s::uuid IS NULL OR id>%s::uuid) ORDER BY id', (org,viewer,after,after))
        while rows := cursor.fetchmany(100):
            for row in rows:
                projects = set(row['project_ids'])
                if project_id and project_id not in projects:
                    continue
                if scope is not None and (not projects or not projects <= scope):
                    continue
                history = read_history(conn,org,viewer,str(row['id']))
                if not history:
                    continue
                latest = history[-1]
                # A historical readable revision must not masquerade as the current one.
                current = conn.execute('SELECT max(id) AS id FROM portfolio_fact_revisions WHERE fact_id=%s', (row['id'],)).fetchone()['id']
                if latest['revision_id'] != current:
                    continue
                result.append(latest)
                if len(result) > limit:
                    return {'items':result[:limit], 'next':str(result[limit-1]['id'])}
    return {'items':result,'next':None}


def correct(conn, org, viewer, fact_id, expected_revision, statement, evidence_id, reason,
            *, effective_from=None, effective_until=None):
    fact_id, evidence_id = str(UUID(fact_id)), str(UUID(evidence_id))
    statement, reason = statement.strip(), reason.strip()
    if not 1 <= len(statement) <= 400 or not 1 <= len(reason) <= 1000:
        raise ValueError('Provide a correction of up to 400 characters and a reason of up to 1000 characters.')
    start = date.fromisoformat(effective_from) if effective_from else None
    end = date.fromisoformat(effective_until) if effective_until else None
    if start and end and start > end:
        raise ValueError('The end date must be on or after the start date.')
    with conn.transaction():
        fact = conn.execute('SELECT * FROM portfolio_facts WHERE org_id=%s AND id=%s FOR UPDATE', (org,fact_id)).fetchone()
        if not fact or fact['status'] != 'active':
            raise ValueError('This active interpretation is unavailable.')
        history = read_history(conn,org,viewer,fact_id)
        latest = conn.execute('SELECT max(id) AS id FROM portfolio_fact_revisions WHERE fact_id=%s', (fact_id,)).fetchone()['id']
        if not history or latest != expected_revision or history[-1]['revision_id'] != latest:
            raise ValueError('The interpretation or its evidence changed. Reload before correcting it.')
        from pmo_agents.portfolio_intelligence.item_actions import leads_without_managing
        if leads_without_managing(conn,org,viewer,fact['project_ids']):
            raise ValueError('Ask the project manager to review this correction.')
        source = conn.execute("SELECT body FROM inbox_messages WHERE org_id=%s AND id=%s AND source_state='current'", (org,evidence_id)).fetchone()
        refs = list(fact['evidence_refs'])
        from pmo_agents.source_facts import body_hash
        if not source:
            raise ValueError('The supporting source is unavailable.')
        correction_ref={'inbox_message_id':evidence_id,'source_body_hash':body_hash(source['body']),'role':'fact_correction'}
        if correction_ref not in refs:
            refs.append(correction_ref)
        if not can_see(evidence_readers(conn,org,refs),viewer):
            raise ValueError('The supporting evidence is unavailable.')
        # Preserve the existing audience; a correction may never widen access.
        audience = evidence_readers(conn,org,refs)
        if fact['audience']=='org' and audience is not None:
            raise ValueError('A shared interpretation requires shareable supporting evidence.')
        conn.execute('UPDATE portfolio_facts SET statement=%s,evidence_refs=%s::jsonb,effective_from=%s,effective_until=%s,'
                     'corrected_by_user_id=%s,correction_note=%s WHERE id=%s',
                     (statement,json.dumps(refs),start,end,viewer,reason,fact_id))


def coverage(conn, org, viewer, project_id=None):
    """Describes readable stored records, never upstream completeness or sync health."""
    scope = _viewer_scope(conn,org,viewer)
    if scope == set() or (project_id and scope is not None and project_id not in scope):
        return []
    counts = {}
    with conn.cursor(name='memory_coverage_' + uuid4().hex) as cursor:
        cursor.execute('SELECT m.id,m.source,m.source_state,COALESCE(m.occurred_at,m.created_at) AS at,'
                       'ARRAY(SELECT l.project_id::text FROM project_evidence_links l JOIN projects p ON p.id=l.project_id '
                       'WHERE l.inbox_message_id=m.id AND p.org_id=m.org_id) AS projects '
                       'FROM inbox_messages m WHERE m.org_id=%s ORDER BY m.id', (org,))
        while rows := cursor.fetchmany(250):
            allowed = message_readers(conn,org,[str(r['id']) for r in rows])
            for row in rows:
                projects = set(row['projects'])
                if project_id and project_id not in projects:
                    continue
                if scope is not None and (not projects or not projects<=scope):
                    continue
                if not can_see(allowed.get(str(row['id']),frozenset()),viewer):
                    continue
                key = row['source']
                value = counts.setdefault(key,{'source':key,'count':0,'first':row['at'],'last':row['at']})
                value['count']+=1
                value['first'],value['last']=min(value['first'],row['at']),max(value['last'],row['at'])
    return sorted(counts.values(),key=lambda r:r['source'])


def current_plans(conn,org,viewer,project_id=None):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    scope=_viewer_scope(conn,org,viewer)
    if scope==set() or (project_id and scope is not None and project_id not in scope):
        return []
    projects=conn.execute('SELECT id,project_name,target_completion_date FROM projects WHERE org_id=%s '
                          'AND (%s OR id=ANY(%s::uuid[])) AND (%s::uuid IS NULL OR id=%s) ORDER BY project_name,id LIMIT 25',
                          (org,scope is None,sorted(scope or []),project_id,project_id)).fetchall()
    view=AttentionView.for_member(conn,org,viewer)
    result=[]
    for project in projects:
        pending=[]
        for proposal in conn.execute("SELECT id FROM state_change_proposals WHERE org_id=%s AND project_id=%s AND status='open' ORDER BY created_at,id",(org,project['id'])).fetchall():
            item=view.item('proposal',str(proposal['id']))
            if item:
                pending.append({'id':str(proposal['id']),'headline':item['headline']})
        result.append({**project,'pending':pending})
    return result
