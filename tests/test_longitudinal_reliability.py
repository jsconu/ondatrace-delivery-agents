"""New regression scenarios: actual memory readers and reasoning, with scripted model outputs."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from pmo_agents import portfolio_reasoning as pr
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory
from pmo_agents.portfolio_intelligence.decision_outcomes import record_outcome
from pmo_agents.reasoning_payload import compact_evidence, expand_evidence
from tests.test_longitudinal_memory import (
    NOW, RISK, history, read, _seed_outcome_cohort, _set_risk_event_time,
    upsert_risk_from_candidate, resolve_risk, project, message,
)
from tests.test_portfolio_reasoning import Model, _message, _insight, _label, ORION


def test_in_place_outcome_correction_pauses_accepted_lesson(pg_conn, org_id, member_id):
    _seed_outcome_cohort(pg_conn, org_id)
    report = read(pg_conn, org_id, member_id)
    key = report['lesson_candidates'][0]['pattern_key']
    memory.accept_personal_lesson(pg_conn, org_id, member_id, key)
    did = report['outcome_patterns'][0]['citations'][0]['decision_id']
    record_outcome(pg_conn, did, outcome_status='failed', summary='Corrected after review', evidence=[])
    pg_conn.execute('UPDATE decision_records SET outcome_checked_at=%s WHERE id=%s', (NOW-timedelta(days=1),did))
    after = read(pg_conn, org_id, member_id)
    assert not after['personal_lessons']
    assert len(after['stale_personal_lessons']) == 1
    assert after['lesson_candidates'][0]['pattern_key'] != key


def test_current_risk_episode_excludes_resolved_interval(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Reopened yesterday')
    upsert_risk_from_candidate(pg_conn, pid, 'vendor', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'opened', NOW-timedelta(days=300))
    resolve_risk(pg_conn, pid, 'vendor', resolution_evidence=[{'decision_id':'resolution'}], resolved_by='owner')
    _set_risk_event_time(pg_conn, pid, 'resolved', NOW-timedelta(days=290))
    upsert_risk_from_candidate(pg_conn, pid, 'vendor', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'reopened', NOW-timedelta(days=1))
    report = read(pg_conn, org_id, member_id)
    assert [p['kind'] for p in report['risk_patterns']] == ['reopened_risk']
    assert report['risk_patterns'][0]['current_open_days'] == 1
    assert report['risk_patterns'][0]['lifetime_days'] == 300


def test_revoked_risk_does_not_affect_any_count(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Restricted')
    source = message(pg_conn, org_id, 'Source')
    upsert_risk_from_candidate(pg_conn, pid, 'vendor', {**RISK,'evidence':[{'message_id':source}]}, None)
    _set_risk_event_time(pg_conn, pid, 'opened', NOW-timedelta(days=90))
    assert read(pg_conn, org_id, member_id)['risk_event_count'] == 1
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    report = read(pg_conn, org_id, member_id)
    assert report['risk_event_count'] == report['risk_count'] == 0


def test_shared_background_never_promotes_personal_history_or_lessons(pg_conn, org_id, member_id):
    history(pg_conn, org_id, 'Shared')
    history(pg_conn, org_id, 'PRIVATE HISTORY', member_id)
    _seed_outcome_cohort(pg_conn, org_id)
    report = read(pg_conn, org_id, member_id)
    memory.accept_personal_lesson(pg_conn, org_id, member_id, report['lesson_candidates'][0]['pattern_key'])
    shared = memory.build_shared_memory(pg_conn, org_id, as_of=NOW)
    assert 'PRIVATE HISTORY' not in json.dumps(shared, default=str)
    assert shared['personal_lessons'] == []
    assert len(shared['patterns']) == 1


def test_formatter_reserves_obligations_and_citations_under_budget(pg_conn, org_id, member_id):
    _,_,_,decisions = history(pg_conn,org_id)
    report = read(pg_conn,org_id,member_id)
    report['old_findings'] = [{'id':'old-17','headline':'Confirm supplier commitment',
                            'age_days':730,'needs_confirmation':True,'severity':'high'}]
    report['old_finding_count'] = 1
    block = memory.format_memory_context(report)
    assert 'Confirm supplier commitment' in block and 'old-17' in block
    assert decisions[0] in block
    report['patterns'] *= 30
    bounded = memory.format_memory_context(report,max_chars=1200)
    assert len(bounded) <= 1200 and 'old-17' in bounded and 'omitted_from_compact_context' in bounded


@pytest.mark.parametrize('resolution', [None, {}, {'key':'slip','reason':'done','evidence':[]},
    {'key':'slip','reason':'done','evidence':['E99']}, {'key':'unknown','reason':'done','evidence':['E1']}])
def test_omission_or_invalid_resolution_preserves_open_finding(pg_conn, org_id, resolution):
    _message(pg_conn,org_id,ORION)
    pr.run_pass(pg_conn,org_id,llm_client=Model(lambda t:[_insight('slip',_label(t,ORION))]),now=NOW)
    _message(pg_conn,org_id,'Routine unrelated update')
    model=Model(lambda t:{'insights':[], 'resolved':[] if resolution is None else [resolution]})
    result=pr.run_pass(pg_conn,org_id,llm_client=model,now=NOW+timedelta(days=90))
    assert result['resolved']==0 and result['open']==1
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE finding_type=%s",(pr.FINDING_TYPE,)).fetchone()['status']=='open'


def test_resolution_is_audited_and_reauthorized(pg_conn,org_id):
    _message(pg_conn,org_id,ORION)
    pr.run_pass(pg_conn,org_id,llm_client=Model(lambda t:[_insight('slip',_label(t,ORION))]),now=NOW)
    confirm='Owner confirms delivery accepted'
    source=_message(pg_conn,org_id,confirm)
    model=Model(lambda t:{'insights':[], 'resolved':[{'key':'slip','reason':'Accepted delivery','evidence':[_label(t,confirm)]}]})
    result=pr.run_pass(pg_conn,org_id,llm_client=model,now=NOW+timedelta(days=1))
    assert result['resolved']==1
    row=pg_conn.execute("SELECT evidence_refs FROM portfolio_findings WHERE finding_type=%s",(pr.FINDING_TYPE,)).fetchone()
    assert source in json.dumps(row['evidence_refs']) and 'Accepted delivery' in json.dumps(row['evidence_refs'])


def test_long_term_memory_reaches_real_reasoning_request(pg_conn, org_id, member_id):
    history(pg_conn,org_id,'Shared years')
    history(pg_conn,org_id,'PERSONAL years',member_id)
    public=Model(lambda t:[]);personal=Model(lambda t:[])
    pr.run_pass(pg_conn,org_id,llm_client=public,now=NOW)
    pr.run_pass(pg_conn,org_id,member_id,llm_client=personal,now=NOW)
    assert 'Shared years' in public.turns[0]['longitudinal_memory']
    assert 'PERSONAL years' not in public.turns[0]['longitudinal_memory']
    assert 'PERSONAL years' in personal.turns[0]['longitudinal_memory']


def test_lossless_repeated_text_compression_preserves_every_origin():
    text='Supplier release date needs review. '*40
    rows=[{'label':f'E{i}','text':text,'author':f'Author {i}','projects':[f'Project {i}']} for i in range(20)]
    seen,new=compact_evidence(rows[:10],rows[10:])
    assert expand_evidence(seen+new)==rows
    assert len(json.dumps(seen+new))<len(json.dumps(rows))/4
    assert rows[1]['text']==text  # never mutate source input


def test_deadline_crossing_triggers_reasoning_without_new_messages(pg_conn,org_id):
    pid=project(pg_conn,org_id,'Deadline')
    pg_conn.execute("UPDATE projects SET status='finalized',target_completion_date=%s WHERE id=%s",(NOW.date()+timedelta(days=8),pid))
    model=Model(lambda t:[])
    pr.run_pass(pg_conn,org_id,llm_client=model,now=NOW)
    assert pr.run_pass(pg_conn,org_id,llm_client=model,now=NOW+timedelta(hours=1))=={'skipped':'unchanged'}
    pr.run_pass(pg_conn,org_id,llm_client=model,now=NOW+timedelta(days=1))
    assert len(model.turns)==2


def test_summary_only_correction_invalidates_lesson_and_hides_old_wording(pg_conn, org_id, member_id):
    _seed_outcome_cohort(pg_conn, org_id)
    before = read(pg_conn, org_id, member_id)
    key = before['lesson_candidates'][0]['pattern_key']
    memory.accept_personal_lesson(pg_conn, org_id, member_id, key)
    accepted = read(pg_conn, org_id, member_id)['personal_lessons'][0]['content']
    did = before['outcome_patterns'][0]['citations'][0]['decision_id']
    # Same IDs, status, and checked timestamp: text/evidence corrections still change support.
    pg_conn.execute("UPDATE decision_records SET outcome_summary='Revised interpretation' WHERE id=%s", (did,))
    after = read(pg_conn, org_id, member_id)
    assert not after['personal_lessons']
    assert accepted not in json.dumps(after['stale_personal_lessons'], default=str)
    assert after['outcome_patterns'][0]['key'] != key


def test_real_request_compacts_duplicates_and_records_content_free_measurements(pg_conn, org_id):
    from pmo_agents import agent_config
    from pmo_agents.llm_simulated import SimulatedClient
    body = 'Routine weekly project status without new commitments. ' * 12
    for _ in range(10):
        _message(pg_conn, org_id, body)
    pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW)
    state = agent_config.get_config(pg_conn, pr.AGENT, f'state:{pr.ORG}', org_id)
    metrics = state['request_metrics']
    assert metrics['request_chars'] < metrics['uncompressed_chars'] * .6
    assert metrics['evidence_count'] == 10 and metrics['model_attempts'] == 1
    assert body not in json.dumps(metrics)
