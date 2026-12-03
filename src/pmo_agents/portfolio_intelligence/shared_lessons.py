"""Reviewed shared lessons tied to currently valid, entirely shareable outcome cohorts."""
from datetime import datetime, timedelta, timezone

from pmo_agents.portfolio_intelligence.personal_lesson_memory import _candidate
from pmo_agents.portfolio_intelligence.evidence_chain import item_readers
from pmo_agents.source_access import EVERYONE


def enrich(conn, org, report, now, *, shared=False):
    if not shared:
        return {**report,'shared_lessons':[],'shared_lesson_candidates':[]}
    candidates = []
    for pattern in report.get('outcome_patterns') or []:
        decisions = [('decision',str(c['decision_id'])) for c in pattern.get('citations') or [] if c.get('decision_id')]
        audiences = item_readers(conn,org,decisions)
        if not decisions or any(audiences.get(d,frozenset()) is not EVERYONE for d in decisions):
            continue
        candidate = _candidate('decision_outcome',pattern)
        candidates.append({'key':pattern['key'],'content':candidate['content']})
    rows = {r['source_key']:r for r in conn.execute('SELECT * FROM shared_memory_lessons WHERE org_id=%s',(org,)).fetchall()}
    active, proposed = [], []
    for candidate in candidates:
        row=rows.get(candidate['key'])
        if row and row['content']==candidate['content']:
            candidate={**candidate,'id':str(row['id']),'status':row['status'],'review_after':row['review_after']}
            if row['status']=='active' and row['review_after'] and row['review_after']>now:
                active.append(candidate)
            elif row['status']!='archived':
                proposed.append(candidate)
        elif not row:
            proposed.append({**candidate,'id':None,'status':'candidate','review_after':None})
    return {**report,'shared_lessons':active,'shared_lesson_candidates':proposed}


def propose(conn,org,actor,key):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_shared_memory
    if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id=%s AND user_id=%s AND (is_owner OR can_access_portfolio)',(org,actor)).fetchone():
        raise ValueError('This lesson is unavailable.')
    report=build_shared_memory(conn,org)
    candidate=next((c for c in report['shared_lesson_candidates'] if c['key']==key),None)
    if not candidate:
        raise ValueError('Only a current lesson backed entirely by shareable evidence can be proposed.')
    with conn.transaction():
        row=conn.execute("INSERT INTO shared_memory_lessons(org_id,source_key,content,proposed_by) VALUES(%s,%s,%s,%s) "
                         'ON CONFLICT(org_id,source_key) DO NOTHING RETURNING id',(org,key,candidate['content'],actor)).fetchone()
        if row:
            conn.execute("INSERT INTO shared_memory_lesson_events(lesson_id,actor_user_id,action) VALUES(%s,%s,'proposed')",(row['id'],actor))


def review(conn,org,actor,lesson_id,action):
    if action not in ('approve','archive'):
        raise ValueError('Choose approve or archive.')
    member=conn.execute('SELECT is_owner FROM user_orgs WHERE org_id=%s AND user_id=%s',(org,actor)).fetchone()
    if not member or not member['is_owner']:
        raise ValueError('An organization Owner reviews shared guidance.')
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_shared_memory
    with conn.transaction():
        row=conn.execute('SELECT * FROM shared_memory_lessons WHERE org_id=%s AND id=%s FOR UPDATE',(org,lesson_id)).fetchone()
        if not row:
            raise ValueError('This lesson is unavailable.')
        if action=='approve':
            report=build_shared_memory(conn,org)
            choices=report['shared_lessons']+report['shared_lesson_candidates']
            if not any(c.get('id')==str(row['id']) for c in choices):
                raise ValueError('Supporting outcome history changed. Propose a current lesson.')
        status='active' if action=='approve' else 'archived'
        if row['status']==status and action=='archive':
            return
        conn.execute('UPDATE shared_memory_lessons SET status=%s,reviewed_by=%s,review_after=%s WHERE id=%s',
                     (status,actor,datetime.now(timezone.utc)+timedelta(days=90),lesson_id))
        conn.execute('INSERT INTO shared_memory_lesson_events(lesson_id,actor_user_id,action) VALUES(%s,%s,%s)',(lesson_id,actor,action))
