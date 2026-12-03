"""Decision execution history: quick reference without recreating a PM system."""
from fastapi import APIRouter, Depends, Request, Form, HTTPException
from fastapi.responses import RedirectResponse
from uuid import UUID

from pmo_agents.portfolio_intelligence.decision_history import list_visible_decisions
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get('/orgs/{org_id}/long-term-memory')
def long_term_memory_view(org_id: str, request: Request, project_id: UUID | None = None, after: UUID | None = None,
                          saved: bool = False,
                          user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_memory
    report = build_memory(conn, org_id, str(user['id']), project_id=str(project_id) if project_id else None)
    from pmo_agents import memory_workspace
    facts = memory_workspace.visible_facts(conn,org_id,str(user['id']),str(project_id) if project_id else None,after=str(after) if after else None)
    from pmo_agents.portfolio_intelligence.longitudinal_memory import _viewer_scope,build_shared_memory
    team = build_shared_memory(conn,org_id) if _viewer_scope(conn,org_id,str(user['id'])) is None else None
    return templates.TemplateResponse(request, 'long_term_memory.html',
                                      {'org_id': org_id, 'active_nav': 'long-term-memory', 'memory': report,
                                       'memory_facts':facts,'team_memory':team,'current_plans':memory_workspace.current_plans(conn,org_id,str(user['id']),str(project_id) if project_id else None),
                                       'can_review_team_lessons':bool(request.state.org_membership['is_owner']),
                                       'memory_coverage':memory_workspace.coverage(conn,org_id,str(user['id']),str(project_id) if project_id else None),'saved':saved},
                                      headers={'Cache-Control': 'no-store, private'})


@router.get('/orgs/{org_id}/long-term-memory/facts/{fact_id}')
def fact_memory_view(org_id: str, fact_id: UUID, request: Request, saved: bool = False,
                     user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.fact_history import read_history
    history = read_history(conn,org_id,str(user['id']),str(fact_id))
    latest = conn.execute('SELECT max(id) AS id FROM portfolio_fact_revisions WHERE org_id=%s AND fact_id=%s', (org_id,fact_id)).fetchone()['id']
    if not history or history[-1]['revision_id'] != latest:
        raise HTTPException(status_code=404,detail='This interpretation is unavailable.')
    from pmo_agents.source_access import message_readers, can_see
    sources = conn.execute("SELECT id,author,body FROM inbox_messages WHERE org_id=%s AND source_state='current' ORDER BY created_at DESC,id LIMIT 100", (org_id,)).fetchall()
    audiences = message_readers(conn,org_id,[str(s['id']) for s in sources])
    choices = [{'id':str(s['id']),'label':(s['author'] or 'Source')+': '+s['body'][:140]} for s in sources
               if can_see(audiences.get(str(s['id']),frozenset()),str(user['id']))]
    mids = sorted({str(ref.get('inbox_message_id') or ref.get('message_id')) for entry in history for ref in entry['evidence_refs']
                   if ref.get('inbox_message_id') or ref.get('message_id')})
    supporting = conn.execute('SELECT id,source,author,body,occurred_at FROM inbox_messages WHERE org_id=%s AND id=ANY(%s::uuid[]) ORDER BY created_at,id', (org_id,mids)).fetchall()
    return templates.TemplateResponse(request,'memory_fact.html',{'org_id':org_id,'active_nav':'long-term-memory',
        'fact':history[-1],'history':history,'sources':choices,'supporting_sources':supporting,'saved':saved},headers={'Cache-Control':'no-store, private'})


@router.post('/orgs/{org_id}/long-term-memory/facts/{fact_id}/correct')
def correct_fact_memory(org_id: str, fact_id: UUID, revision: int = Form(...), statement: str = Form(...),
                        evidence_id: UUID = Form(...), reason: str = Form(...), effective_from: str = Form(''),
                        effective_until: str = Form(''), user=Depends(require_org_access),conn=Depends(get_db)):
    from pmo_agents.memory_workspace import correct
    try:
        correct(conn,org_id,str(user['id']),str(fact_id),revision,statement,str(evidence_id),reason,
                effective_from=effective_from or None,effective_until=effective_until or None)
    except ValueError as exc:
        raise HTTPException(status_code=400,detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory/facts/{fact_id}?saved=true',status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/team-lessons/propose')
def propose_team_lesson(org_id: str, key: str=Form(...),user=Depends(require_org_access),conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.shared_lessons import propose
    try:
        propose(conn,org_id,str(user['id']),key)
    except ValueError as exc:
        raise HTTPException(status_code=400,detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory?saved=true',status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/team-lessons/{lesson_id}/review')
def review_team_lesson(org_id: str, lesson_id: UUID,action: str=Form(...),user=Depends(require_org_access),conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.shared_lessons import review
    try:
        review(conn,org_id,str(user['id']),str(lesson_id),action)
    except ValueError as exc:
        raise HTTPException(status_code=400,detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory?saved=true',status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/review')
def long_term_memory_review(org_id: str, pattern_key: str = Form(...), reason: str = Form(...),
                            user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import review_pattern
    try:
        review_pattern(conn, org_id, str(user['id']), pattern_key, reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory', status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/restore')
def long_term_memory_restore(org_id: str, pattern_key: str = Form(...),
                             user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import restore_pattern
    restore_pattern(conn,org_id,str(user['id']),pattern_key)
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory', status_code=303)



@router.post('/orgs/{org_id}/long-term-memory/lessons/accept')
def long_term_lesson_accept(
    org_id: str, pattern_key: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import accept_personal_lesson
    try:
        accept_personal_lesson(conn, org_id, str(user['id']), pattern_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory', status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/lessons/reject')
def long_term_lesson_reject(
    org_id: str, pattern_key: str = Form(...), reason: str = Form('not_useful'),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import reject_personal_lesson
    try:
        reject_personal_lesson(conn, org_id, str(user['id']), pattern_key, reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory', status_code=303)


@router.post('/orgs/{org_id}/long-term-memory/lessons/archive')
def long_term_lesson_archive(
    org_id: str, pattern_key: str = Form(...), reason: str = Form('no_longer_useful'),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import archive_personal_lesson
    try:
        archive_personal_lesson(conn, org_id, str(user['id']), pattern_key, reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/long-term-memory', status_code=303)


@router.get("/orgs/{org_id}/decisions")
def decisions_view(
    org_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    decisions = list_visible_decisions(conn, org_id, str(user["id"]))
    return templates.TemplateResponse(
        request,
        "decisions.html",
        {
            "org_id": org_id,
            "active_nav": "decisions",
            "decisions": decisions,
        },
    )
