from datetime import datetime,timezone,timedelta
import pytest
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory,shared_lessons
from tests.test_longitudinal_memory import _seed_outcome_cohort
from tests.test_portfolio_reasoning import _owner


def test_shared_lesson_requires_review_and_expires(pg_conn,org_id,member_id):
    owner=_owner(pg_conn,org_id)
    _seed_outcome_cohort(pg_conn,org_id)
    report=memory.build_shared_memory(pg_conn,org_id)
    assert report['shared_lessons']==[]
    candidate=report['shared_lesson_candidates'][0]
    shared_lessons.propose(pg_conn,org_id,member_id,candidate['key'])
    lesson=pg_conn.execute('SELECT id FROM shared_memory_lessons WHERE org_id=%s',(org_id,)).fetchone()['id']
    with pytest.raises(ValueError): shared_lessons.review(pg_conn,org_id,member_id,str(lesson),'approve')
    shared_lessons.review(pg_conn,org_id,owner,str(lesson),'approve')
    assert memory.build_shared_memory(pg_conn,org_id)['shared_lessons']
    assert not memory.build_shared_memory(pg_conn,org_id,as_of=datetime.now(timezone.utc)+timedelta(days=91))['shared_lessons']
    shared_lessons.review(pg_conn,org_id,owner,str(lesson),'archive')
    assert not memory.build_shared_memory(pg_conn,org_id)['shared_lessons']


def test_changed_outcome_suspends_shared_lesson(pg_conn,org_id):
    owner=_owner(pg_conn,org_id)
    _seed_outcome_cohort(pg_conn,org_id)
    candidate=memory.build_shared_memory(pg_conn,org_id)['shared_lesson_candidates'][0]
    shared_lessons.propose(pg_conn,org_id,owner,candidate['key'])
    lesson=pg_conn.execute('SELECT id FROM shared_memory_lessons WHERE org_id=%s',(org_id,)).fetchone()['id']
    shared_lessons.review(pg_conn,org_id,owner,str(lesson),'approve')
    pg_conn.execute("UPDATE decision_records SET outcome_summary='Corrected result' WHERE org_id=%s",(org_id,))
    assert memory.build_shared_memory(pg_conn,org_id)['shared_lessons']==[]
