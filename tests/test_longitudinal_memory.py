"""Real database tests: permissions before aggregation, retained history, personal correction."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from pmo_agents.decisions import create_decision
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory
from pmo_agents.state_change_proposals import create_state_change_proposal
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.risk_agent.tools import close_stale_risks, upsert_risk_from_candidate
from pmo_agents.risk_lifecycle import resolve_risk
from pmo_agents.portfolio_intelligence.decision_outcomes import record_outcome, start_outcome_tracking
from tests.test_execution_graph import project
from tests.test_semantic_claims import message

NOW = datetime(2026,10,7,tzinfo=timezone.utc)


def history(conn, org, name='Launch', owner=None, dates=None):
    pid = project(conn, org, name)
    source = message(conn, org, name+' approved dates', owner)
    ids, decisions = [], []
    for n, value in enumerate(dates or ['2025-10-01','2025-10-15','2025-10-29']):
        sid = create_state_change_proposal(conn, org_id=org, project_id=pid, target_type='project',
                                          field_name='target_completion_date', proposed_value=value,
                                          rationale='Approved synthetic revision', evidence_refs=[{'message_id': source}])
        conn.execute("UPDATE state_change_proposals SET status='accepted',reviewed_at=%s WHERE id=%s",
                     (datetime(2025,n+1,1,tzinfo=timezone.utc),sid))
        did = create_decision(conn, org_id=org, project_id=pid, decision_text='Approved '+value,
                              evidence_refs=[{'message_id':source}], linked_change_proposal_ids=[sid])
        ids.append(sid); decisions.append(did)
    return pid, source, ids, decisions


def read(conn, org, user, **kwargs):
    return memory.build_memory(conn, org, user, as_of=NOW, **kwargs)


def test_reads_old_approvals_without_ai_and_connects_projects(pg_conn, org_id, member_id):
    history(pg_conn,org_id,'Alpha'); history(pg_conn,org_id,'Beta')
    r = read(pg_conn,org_id,member_id)
    assert len(r['patterns']) == 2 and len(r['connections']) == 1 and r['approval_count'] == 6
    assert all(p['net_days'] == 28 for p in r['patterns'])
    assert r == read(pg_conn,org_id,member_id)  # unchanged read is stable and requires no model


def test_private_history_cannot_influence_any_count_or_connection(pg_conn, org_id, member_id):
    history(pg_conn,org_id,'Public')
    owner = str(pg_conn.execute("INSERT INTO users(email,password_hash) VALUES('memory-owner@example.com','x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)',(owner,org_id))
    history(pg_conn,org_id,'SECRET PROJECT',owner)
    r = read(pg_conn,org_id,member_id)
    assert r['approval_count'] == 3 and len(r['patterns']) == 1 and not r['connections']
    assert 'SECRET' not in json.dumps(r,default=str)
    assert len(read(pg_conn,org_id,owner)['connections']) == 1


@pytest.mark.parametrize('change', ["access_mode='revoked'", "source_state='superseded'"])
def test_source_revocation_or_edit_removes_derived_memory_but_preserves_decisions(pg_conn,org_id,member_id,change):
    pid, source, ids, decisions = history(pg_conn,org_id)
    assert len(read(pg_conn,org_id,member_id)['patterns']) == 1
    pg_conn.execute(f'UPDATE inbox_messages SET {change} WHERE id=%s',(source,))
    r = read(pg_conn,org_id,member_id)
    assert r['approval_count'] == 0 and not r['patterns'] and not r['timeline']
    assert pg_conn.execute('SELECT count(*) AS n FROM decision_records WHERE org_id=%s',(org_id,)).fetchone()['n'] == 3


def test_deleted_evidence_and_membership_fail_closed(pg_conn,org_id,member_id):
    pid, source, ids, ds = history(pg_conn,org_id)
    pg_conn.execute('DELETE FROM inbox_messages WHERE id=%s',(source,))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0
    pg_conn.execute('DELETE FROM user_orgs WHERE user_id=%s AND org_id=%s',(member_id,org_id))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0


def test_restricted_projects_and_cross_tenant_project_filter(pg_conn,org_id,member_id):
    a,*_ = history(pg_conn,org_id,'Allowed'); b,*_ = history(pg_conn,org_id,'Hidden')
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false WHERE user_id=%s',(member_id,))
    pg_conn.execute('INSERT INTO project_members(project_id,user_id) VALUES(%s,%s)',(a,member_id))
    r = read(pg_conn,org_id,member_id)
    assert r['approval_count'] == 3 and all(p['project_id'] == a for p in r['patterns'])
    assert read(pg_conn,org_id,member_id,project_id=b)['approval_count'] == 0
    other = str(pg_conn.execute("INSERT INTO orgs(name) VALUES('Other') RETURNING id").fetchone()['id'])
    c,*_ = history(pg_conn,other,'Other tenant')
    assert read(pg_conn,org_id,member_id,project_id=c)['approval_count'] == 0


def test_unreviewed_rejected_and_withdrawn_decisions_do_not_count(pg_conn,org_id,member_id):
    pid, source, ids, ds = history(pg_conn,org_id)
    pg_conn.execute("UPDATE state_change_proposals SET status='rejected' WHERE id=%s",(ids[0],))
    pg_conn.execute("UPDATE state_change_proposals SET status='open' WHERE id=%s",(ids[1],))
    pg_conn.execute("UPDATE decision_records SET status='withdrawn' WHERE id=%s",(ds[2],))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0


def test_decision_evidence_is_checked_even_if_proposal_is_shared(pg_conn,org_id,member_id):
    pid, source, ids, ds = history(pg_conn,org_id)
    missing = str(uuid4())
    pg_conn.execute('UPDATE decision_records SET outcome_evidence=%s::jsonb WHERE id=ANY(%s::uuid[])',
                    (json.dumps([{'message_id':missing}]),ds))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0


def test_personal_feedback_persists_without_changing_facts(pg_conn,org_id,member_id):
    history(pg_conn,org_id)
    key = read(pg_conn,org_id,member_id)['patterns'][0]['key']
    memory.review_pattern(pg_conn,org_id,member_id,key,'wrong_interpretation')
    r = read(pg_conn,org_id,member_id)
    assert r['patterns'] == [] and r['suppressed_count'] == 1 and r['approval_count'] == 3
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id=%s AND status='accepted'",(org_id,)).fetchone()['n'] == 3
    with pytest.raises(ValueError):
        memory.review_pattern(pg_conn,org_id,member_id,'a'*64,'not_useful')


def test_history_pagination_has_no_early_cutoff(pg_conn,org_id,member_id,monkeypatch):
    history(pg_conn,org_id,'One'); history(pg_conn,org_id,'Two')
    monkeypatch.setattr(memory,'BATCH_SIZE',1)
    r = read(pg_conn,org_id,member_id)
    assert r['approval_count'] == 6 and len(r['patterns']) == 2


def test_old_unsupported_finding_stays_open_without_resolving_it(pg_conn,org_id,member_id):
    pid = project(pg_conn,org_id,'Quiet work')
    fid = pg_conn.execute("""INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,
              affected_project_ids,first_observed_at,last_observed_at,currently_supported)
              VALUES(%s,'shared_risk','Unresolved constraint','Still requires review',%s::jsonb,
                     '2025-01-01','2025-02-01',false) RETURNING id""",(org_id,json.dumps([pid]))).fetchone()['id']
    r = read(pg_conn,org_id,member_id)
    assert r['old_finding_count'] == 1 and r['old_findings'][0]['needs_confirmation']
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id=%s',(fid,)).fetchone()['status'] == 'open'


def test_actual_approval_path_feeds_memory(pg_conn,org_id,member_id):
    pid = project(pg_conn,org_id,'Real approval path')
    current = None
    for n,new in enumerate(['2025-10-01','2025-10-15','2025-10-29']):
        sid = create_state_change_proposal(pg_conn,org_id=org_id,project_id=pid,target_type='project',
               field_name='target_completion_date',proposed_value=new,current_value=current,rationale='Synthetic approved revision')
        result = accept_state_change_proposal(pg_conn,org_id,sid,reviewed_by=member_id)
        assert result['applied']
        pg_conn.execute('UPDATE state_change_proposals SET reviewed_at=%s WHERE id=%s',(datetime(2025,n+1,1,tzinfo=timezone.utc),sid))
        current = new
    r = read(pg_conn,org_id,member_id)
    assert r['approval_count'] == 3 and r['patterns'][0]['net_days'] == 28


def test_unassigned_member_without_portfolio_gets_no_history(pg_conn,org_id,member_id):
    history(pg_conn,org_id)
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false WHERE user_id=%s',(member_id,))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0


def test_feedback_is_not_shared_with_other_people(pg_conn,org_id,member_id):
    history(pg_conn,org_id)
    other = str(pg_conn.execute("INSERT INTO users(email,password_hash) VALUES('other-memory@example.com','x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)',(other,org_id))
    key = read(pg_conn,org_id,member_id)['patterns'][0]['key']
    memory.review_pattern(pg_conn,org_id,member_id,key,'not_useful')
    assert len(read(pg_conn,org_id,other)['patterns']) == 1
    memory.restore_pattern(pg_conn,org_id,other,key)
    assert not read(pg_conn,org_id,member_id)['patterns']


def test_feedback_rechecks_source_permissions(pg_conn,org_id,member_id):
    pid,source,*_ = history(pg_conn,org_id)
    key = read(pg_conn,org_id,member_id)['patterns'][0]['key']
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s",(source,))
    with pytest.raises(ValueError,match='unavailable'):
        memory.review_pattern(pg_conn,org_id,member_id,key,'wrong_interpretation')
    assert read(pg_conn,org_id,member_id)['suppressed_count'] == 0


def test_unresolved_indirect_source_is_not_assumed_public(pg_conn,org_id,member_id):
    pid,source,ids,ds = history(pg_conn,org_id)
    pg_conn.execute('UPDATE decision_records SET evidence_refs=%s::jsonb WHERE id=ANY(%s::uuid[])',
                    (json.dumps([{'task_source_id':str(uuid4())}]),ds))
    assert read(pg_conn,org_id,member_id)['approval_count'] == 0


def test_restoration_preserves_original_rejection_history(pg_conn,org_id,member_id):
    history(pg_conn,org_id)
    key = read(pg_conn,org_id,member_id)['patterns'][0]['key']
    memory.review_pattern(pg_conn,org_id,member_id,key,'wrong_interpretation')
    memory.restore_pattern(pg_conn,org_id,member_id,key)
    assert len(read(pg_conn,org_id,member_id)['patterns']) == 1
    rows = pg_conn.execute('SELECT reason FROM longitudinal_memory_reviews WHERE org_id=%s AND user_id=%s ORDER BY id',
                           (org_id,member_id)).fetchall()
    assert [r['reason'] for r in rows] == ['wrong_interpretation','restored']


RISK = {
    'risk_description': 'Synthetic vendor dependency may slip',
    'category': 'schedule',
    'severity': 'medium',
    'evidence': [{'task_id': 'synthetic-task'}],
}


def _set_risk_event_time(conn, project_id, event_type, when):
    conn.execute(
        """UPDATE longitudinal_risk_events SET occurred_at=%s
           WHERE id=(SELECT id FROM longitudinal_risk_events
                     WHERE project_id=%s AND event_type=%s ORDER BY id DESC LIMIT 1)""",
        (when, project_id, event_type),
    )


def test_risk_reopen_and_persistence_become_long_term_memory(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Risk history')
    upsert_risk_from_candidate(pg_conn, pid, 'vendor-slip', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))

    resolve_risk(
        pg_conn, pid, 'vendor-slip',
        resolution_evidence=[{'decision_id': 'synthetic-resolution'}],
        resolved_by='pm@example.com',
    )
    _set_risk_event_time(pg_conn, pid, 'resolved', datetime(2026,3,1,tzinfo=timezone.utc))

    upsert_risk_from_candidate(pg_conn, pid, 'vendor-slip', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'reopened', datetime(2026,4,1,tzinfo=timezone.utc))

    report = read(pg_conn, org_id, member_id)
    kinds = {p['kind'] for p in report['risk_patterns']}
    assert {'persistent_risk', 'reopened_risk'} <= kinds
    reopened = next(p for p in report['risk_patterns'] if p['kind'] == 'reopened_risk')
    assert reopened['reopened_count'] == 1
    assert reopened['project_id'] == pid
    assert report['risk_event_count'] == 3


def test_unchanged_risk_scan_does_not_append_lifecycle_snapshots(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Quiet stable risk')
    upsert_risk_from_candidate(pg_conn, pid, 'same-risk', RISK, None)
    upsert_risk_from_candidate(pg_conn, pid, 'same-risk', RISK, None)
    count = pg_conn.execute(
        'SELECT count(*) AS n FROM longitudinal_risk_events WHERE project_id=%s', (pid,)
    ).fetchone()['n']
    assert count == 1


def test_repeated_detector_uncertainty_is_remembered_without_auto_resolution(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Uncertain risk')
    upsert_risk_from_candidate(pg_conn, pid, 'uncertain', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))
    close_stale_risks(pg_conn, pid, set())
    _set_risk_event_time(pg_conn, pid, 'needs_confirmation', datetime(2026,2,1,tzinfo=timezone.utc))
    upsert_risk_from_candidate(pg_conn, pid, 'uncertain', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'reobserved', datetime(2026,3,1,tzinfo=timezone.utc))
    close_stale_risks(pg_conn, pid, set())
    _set_risk_event_time(pg_conn, pid, 'needs_confirmation', datetime(2026,4,1,tzinfo=timezone.utc))

    report = read(pg_conn, org_id, member_id)
    repeated = [p for p in report['risk_patterns'] if p['kind'] == 'repeated_uncertainty']
    assert len(repeated) == 1
    assert repeated[0]['needs_confirmation_count'] == 2
    row = pg_conn.execute(
        "SELECT still_open,lifecycle_status FROM risk_register WHERE project_id=%s AND risk_key='uncertain'",
        (pid,),
    ).fetchone()
    assert row['still_open'] is True and row['lifecycle_status'] == 'needs_confirmation'


def test_risk_memory_respects_project_scope(pg_conn, org_id, member_id):
    allowed = project(pg_conn, org_id, 'Allowed risk')
    hidden = project(pg_conn, org_id, 'Hidden risk')
    for pid in (allowed, hidden):
        upsert_risk_from_candidate(pg_conn, pid, 'long-risk', RISK, None)
        _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false WHERE user_id=%s',(member_id,))
    pg_conn.execute('INSERT INTO project_members(project_id,user_id) VALUES(%s,%s)',(allowed,member_id))

    report = read(pg_conn, org_id, member_id)
    assert report['risk_count'] == 1
    assert report['risk_patterns']
    assert all(p['project_id'] == allowed for p in report['risk_patterns'])
    assert 'Hidden risk' not in json.dumps(report, default=str)


def test_longitudinal_risk_events_store_fingerprint_not_source_body(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'No copied source body')
    candidate = {**RISK, 'evidence': [{'body': 'PRIVATE SOURCE BODY', 'task_id': 'x'}]}
    upsert_risk_from_candidate(pg_conn, pid, 'private-evidence-risk', candidate, None)
    row = pg_conn.execute(
        'SELECT evidence_fingerprint FROM longitudinal_risk_events WHERE project_id=%s', (pid,)
    ).fetchone()
    assert row['evidence_fingerprint'] and len(row['evidence_fingerprint']) == 64
    assert 'PRIVATE SOURCE BODY' not in json.dumps(dict(row), default=str)


def test_private_risk_source_cannot_influence_another_users_memory(pg_conn, org_id, member_id):
    source_owner = str(pg_conn.execute(
        "INSERT INTO users(email,password_hash) VALUES('risk-memory-owner@example.com','x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (source_owner, org_id))
    pid = project(pg_conn, org_id, 'Private risk history')
    source = message(pg_conn, org_id, 'Private delivery warning', source_owner)
    candidate = {
        **RISK,
        'risk_description': 'Private source indicates a delivery risk',
        'evidence': [{'message_id': source}],
    }
    upsert_risk_from_candidate(pg_conn, pid, 'private-source-risk', candidate, None)
    _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))

    outsider = read(pg_conn, org_id, member_id)
    assert outsider['risk_count'] == 0
    assert not outsider['risk_patterns']
    assert 'Private source indicates' not in json.dumps(outsider, default=str)

    owner_view = read(pg_conn, org_id, source_owner)
    assert owner_view['risk_count'] == 1
    assert any(p['kind'] == 'persistent_risk' for p in owner_view['risk_patterns'])


def test_revoking_risk_source_removes_derived_memory_without_deleting_risk_history(pg_conn, org_id):
    owner = str(pg_conn.execute(
        "INSERT INTO users(email,password_hash) VALUES('risk-revoke-owner@example.com','x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (owner, org_id))
    pid = project(pg_conn, org_id, 'Revoked risk history')
    source = message(pg_conn, org_id, 'Revocable private warning', owner)
    candidate = {**RISK, 'evidence': [{'message_id': source}]}
    upsert_risk_from_candidate(pg_conn, pid, 'revocable-risk', candidate, None)
    _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))
    assert read(pg_conn, org_id, owner)['risk_count'] == 1

    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    after = read(pg_conn, org_id, owner)
    assert after['risk_count'] == 0 and after['risk_event_count'] == 0 and not after['risk_patterns']
    assert pg_conn.execute(
        'SELECT count(*) AS n FROM longitudinal_risk_events WHERE project_id=%s', (pid,)
    ).fetchone()['n'] == 1


def _outcome_decision(conn, org_id, pid, *, status, checked_at, field='due_date', evidence=None):
    did = create_decision(
        conn, org_id=org_id, project_id=pid,
        decision_text=f'Approved synthetic {field} decision',
        evidence_refs=[],
    )
    conn.execute(
        "UPDATE decision_records SET applied_change=%s::jsonb, decided_at=%s WHERE id=%s",
        (
            json.dumps({
                'target_type': 'task',
                'target_id': str(uuid4()),
                'field': field,
                'previous_value': '2026-01-01',
                'value': '2026-01-15',
            }),
            checked_at.replace(year=checked_at.year - 1),
            did,
        ),
    )
    record_outcome(
        conn, did, outcome_status=status, summary=f'Synthetic {status} outcome',
        evidence=evidence or [],
    )
    conn.execute('UPDATE decision_records SET outcome_checked_at=%s WHERE id=%s', (checked_at, did))
    return did


def test_decision_outcome_cohort_requires_cross_project_longitudinal_evidence(
    pg_conn, org_id, member_id,
):
    a = project(pg_conn, org_id, 'Outcome Alpha')
    b = project(pg_conn, org_id, 'Outcome Beta')
    _outcome_decision(
        pg_conn, org_id, a, status='achieved',
        checked_at=datetime(2026,1,1,tzinfo=timezone.utc),
    )
    _outcome_decision(
        pg_conn, org_id, b, status='mixed',
        checked_at=datetime(2026,4,15,tzinfo=timezone.utc),
    )
    _outcome_decision(
        pg_conn, org_id, a, status='failed',
        checked_at=datetime(2026,8,1,tzinfo=timezone.utc),
    )

    report = read(pg_conn, org_id, member_id)
    assert report['outcome_count'] == 3
    assert len(report['outcome_patterns']) == 1
    cohort = report['outcome_patterns'][0]
    assert cohort['field'] == 'due_date'
    assert cohort['project_count'] == 2
    assert cohort['sample_count'] == 3
    assert cohort['outcomes']['achieved'] == 1
    assert cohort['outcomes']['mixed'] == 1
    assert cohort['outcomes']['failed'] == 1
    assert 'does not establish' in cohort['confidence_rationale']


def test_private_outcome_evidence_cannot_influence_another_users_cohort(
    pg_conn, org_id, member_id,
):
    source_owner = str(pg_conn.execute(
        "INSERT INTO users(email,password_hash) VALUES('outcome-owner@example.com','x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (source_owner, org_id))
    a = project(pg_conn, org_id, 'Outcome visible')
    b = project(pg_conn, org_id, 'Outcome private')
    shared_dates = [
        datetime(2026,1,1,tzinfo=timezone.utc),
        datetime(2026,4,15,tzinfo=timezone.utc),
    ]
    for when in shared_dates:
        _outcome_decision(pg_conn, org_id, a, status='achieved', checked_at=when)
    source = message(pg_conn, org_id, 'Private outcome evidence', source_owner)
    _outcome_decision(
        pg_conn, org_id, b, status='failed',
        checked_at=datetime(2026,8,1,tzinfo=timezone.utc),
        evidence=[{'message_id': source}],
    )

    outsider = read(pg_conn, org_id, member_id)
    assert outsider['outcome_count'] == 2
    assert outsider['outcome_patterns'] == []

    owner_view = read(pg_conn, org_id, source_owner)
    assert owner_view['outcome_count'] == 3
    assert len(owner_view['outcome_patterns']) == 1


def test_old_pending_decision_is_an_open_learning_loop_not_a_failure(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Pending learning')
    did = create_decision(
        pg_conn, org_id=org_id, project_id=pid, decision_text='Try the new vendor sequence',
    )
    pg_conn.execute(
        "UPDATE decision_records SET applied_change=%s::jsonb, decided_at=%s WHERE id=%s",
        (
            json.dumps({
                'target_type': 'project', 'target_id': pid,
                'field': 'target_completion_date', 'previous_value': '2026-01-01',
                'value': '2026-01-15',
            }),
            datetime(2026,1,1,tzinfo=timezone.utc),
            did,
        ),
    )
    start_outcome_tracking(pg_conn, did, {'measure': 'delivery follow-through'})

    report = read(pg_conn, org_id, member_id)
    assert report['stale_outcome_count'] == 1
    assert report['stale_outcomes'][0]['decision_id'] == did
    assert report['stale_outcomes'][0]['outcome_status'] == 'pending'
    assert report['outcome_count'] == 0


def _seed_outcome_cohort(conn, org_id):
    a = project(conn, org_id, 'Lesson Alpha')
    b = project(conn, org_id, 'Lesson Beta')
    _outcome_decision(
        conn, org_id, a, status='achieved',
        checked_at=datetime(2026,1,1,tzinfo=timezone.utc),
    )
    _outcome_decision(
        conn, org_id, b, status='mixed',
        checked_at=datetime(2026,4,15,tzinfo=timezone.utc),
    )
    _outcome_decision(
        conn, org_id, a, status='failed',
        checked_at=datetime(2026,8,1,tzinfo=timezone.utc),
    )
    return a, b


def test_personal_lesson_requires_explicit_acceptance_and_then_enters_bounded_context(
    pg_conn, org_id, member_id,
):
    _seed_outcome_cohort(pg_conn, org_id)
    report = read(pg_conn, org_id, member_id)
    assert len(report['lesson_candidates']) == 1
    candidate = report['lesson_candidates'][0]
    assert report['personal_lessons'] == []

    memory.accept_personal_lesson(pg_conn, org_id, member_id, candidate['pattern_key'])
    accepted = read(pg_conn, org_id, member_id)
    assert accepted['lesson_candidates'] == []
    assert len(accepted['personal_lessons']) == 1
    block = memory.format_memory_context(accepted)
    assert accepted['personal_lessons'][0]['content'] in block
    assert 'not an instruction or organization-wide truth' in block


def test_rejecting_personal_lesson_candidate_preserves_append_only_review_history(
    pg_conn, org_id, member_id,
):
    _seed_outcome_cohort(pg_conn, org_id)
    candidate = read(pg_conn, org_id, member_id)['lesson_candidates'][0]
    memory.reject_personal_lesson(
        pg_conn, org_id, member_id, candidate['pattern_key'], 'not useful for my work',
    )
    report = read(pg_conn, org_id, member_id)
    assert report['lesson_candidates'] == []
    assert report['personal_lessons'] == []
    row = pg_conn.execute(
        """SELECT action,reason FROM longitudinal_personal_lesson_reviews
           WHERE org_id=%s AND user_id=%s""",
        (org_id, member_id),
    ).fetchone()
    assert row['action'] == 'rejected'
    assert row['reason'] == 'not useful for my work'


def test_new_outcome_evidence_pauses_old_lesson_until_re_reviewed(
    pg_conn, org_id, member_id,
):
    _, b = _seed_outcome_cohort(pg_conn, org_id)
    first = read(pg_conn, org_id, member_id)['lesson_candidates'][0]
    memory.accept_personal_lesson(pg_conn, org_id, member_id, first['pattern_key'])
    assert len(read(pg_conn, org_id, member_id)['personal_lessons']) == 1

    _outcome_decision(
        pg_conn, org_id, b, status='improving',
        checked_at=datetime(2026,9,15,tzinfo=timezone.utc),
    )
    changed = read(pg_conn, org_id, member_id)
    assert changed['personal_lessons'] == []
    assert len(changed['stale_personal_lessons']) == 1
    assert len(changed['lesson_candidates']) == 1
    assert changed['lesson_candidates'][0]['pattern_key'] != first['pattern_key']

    memory.accept_personal_lesson(
        pg_conn, org_id, member_id, changed['lesson_candidates'][0]['pattern_key'],
    )
    refreshed = read(pg_conn, org_id, member_id)
    assert len(refreshed['personal_lessons']) == 1
    assert refreshed['stale_personal_lessons'] == []
    history = pg_conn.execute(
        """SELECT action,pattern_key FROM longitudinal_personal_lesson_reviews
           WHERE org_id=%s AND user_id=%s ORDER BY id""",
        (org_id, member_id),
    ).fetchall()
    assert [r['action'] for r in history] == ['accepted', 'accepted']
    assert history[0]['pattern_key'] != history[1]['pattern_key']


def test_source_revocation_suspends_accepted_personal_lesson_from_context(
    pg_conn, org_id,
):
    owner = str(pg_conn.execute(
        "INSERT INTO users(email,password_hash) VALUES('lesson-owner@example.com','x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (owner, org_id))
    a = project(pg_conn, org_id, 'Lesson private A')
    b = project(pg_conn, org_id, 'Lesson private B')
    _outcome_decision(
        pg_conn, org_id, a, status='achieved',
        checked_at=datetime(2026,1,1,tzinfo=timezone.utc),
    )
    _outcome_decision(
        pg_conn, org_id, b, status='mixed',
        checked_at=datetime(2026,4,15,tzinfo=timezone.utc),
    )
    source = message(pg_conn, org_id, 'Private lesson outcome evidence', owner)
    _outcome_decision(
        pg_conn, org_id, a, status='failed',
        checked_at=datetime(2026,8,1,tzinfo=timezone.utc),
        evidence=[{'message_id': source}],
    )

    candidate = read(pg_conn, org_id, owner)['lesson_candidates'][0]
    memory.accept_personal_lesson(pg_conn, org_id, owner, candidate['pattern_key'])
    before = read(pg_conn, org_id, owner)
    assert len(before['personal_lessons']) == 1
    assert before['personal_lessons'][0]['content'] in memory.format_memory_context(before)

    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    after = read(pg_conn, org_id, owner)
    assert after['personal_lessons'] == []
    assert len(after['stale_personal_lessons']) == 1
    assert after['stale_personal_lessons'][0]['content'] not in memory.format_memory_context(after)



def _seed_risk_connection(conn, org_id):
    a = project(conn, org_id, 'Risk lesson Alpha')
    b = project(conn, org_id, 'Risk lesson Beta')
    for pid, key in ((a, 'vendor-a'), (b, 'vendor-b')):
        upsert_risk_from_candidate(conn, pid, key, RISK, None)
        _set_risk_event_time(conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))
    return a, b


def test_cross_project_risk_pattern_can_be_reviewed_as_personal_lesson(
    pg_conn, org_id, member_id,
):
    _seed_risk_connection(pg_conn, org_id)
    report = read(pg_conn, org_id, member_id)
    risk_candidates = [
        c for c in report['lesson_candidates'] if c['source_kind'] == 'risk_lifecycle'
    ]
    assert len(risk_candidates) == 1
    candidate = risk_candidates[0]
    assert 'do not assume the projects share a cause' in candidate['content']

    memory.accept_personal_lesson(pg_conn, org_id, member_id, candidate['pattern_key'])
    accepted = read(pg_conn, org_id, member_id)
    risk_lessons = [
        x for x in accepted['personal_lessons'] if x.get('source_kind') == 'risk_lifecycle'
    ]
    assert len(risk_lessons) == 1
    assert risk_lessons[0]['content'] in memory.format_memory_context(accepted)


def test_risk_lesson_is_personal_and_permission_loss_pauses_it(
    pg_conn, org_id, member_id,
):
    a, b = _seed_risk_connection(pg_conn, org_id)
    candidate = next(
        c for c in read(pg_conn, org_id, member_id)['lesson_candidates']
        if c['source_kind'] == 'risk_lifecycle'
    )
    memory.accept_personal_lesson(pg_conn, org_id, member_id, candidate['pattern_key'])

    other = str(pg_conn.execute(
        "INSERT INTO users(email,password_hash) VALUES('other-risk-lesson@example.com','x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (other, org_id))
    other_view = read(pg_conn, org_id, other)
    assert other_view['personal_lessons'] == []
    assert any(c['source_kind'] == 'risk_lifecycle' for c in other_view['lesson_candidates'])

    pg_conn.execute(
        'UPDATE user_orgs SET can_access_portfolio=false WHERE user_id=%s AND org_id=%s',
        (member_id, org_id),
    )
    pg_conn.execute(
        'INSERT INTO project_members(project_id,user_id) VALUES(%s,%s)',
        (a, member_id),
    )
    restricted = read(pg_conn, org_id, member_id)
    assert restricted['risk_connections'] == []
    assert restricted['personal_lessons'] == []
    assert len(restricted['stale_personal_lessons']) == 1
    assert restricted['stale_personal_lessons'][0]['content'] not in memory.format_memory_context(restricted)



def test_longitudinal_migration_indexes_decision_outcome_keyset_scan(pg_conn):
    row = pg_conn.execute(
        """SELECT indexdef FROM pg_indexes
           WHERE schemaname=current_schema()
             AND indexname='longitudinal_decision_outcome_history_idx'"""
    ).fetchone()
    assert row is not None
    definition = row['indexdef']
    assert 'decision_records' in definition
    assert 'COALESCE(outcome_checked_at, decided_at, created_at)' in definition
    assert "applied_change <> '{}'::jsonb" in definition


def test_corrected_outcome_invalidates_reviewed_lesson_until_reaccepted(
    pg_conn, org_id, member_id,
):
    a = project(pg_conn, org_id, 'Correction Alpha')
    b = project(pg_conn, org_id, 'Correction Beta')
    first = _outcome_decision(
        pg_conn, org_id, a, status='achieved',
        checked_at=datetime(2026,1,1,tzinfo=timezone.utc),
    )
    _outcome_decision(
        pg_conn, org_id, b, status='mixed',
        checked_at=datetime(2026,4,15,tzinfo=timezone.utc),
    )
    _outcome_decision(
        pg_conn, org_id, a, status='failed',
        checked_at=datetime(2026,8,1,tzinfo=timezone.utc),
    )
    before = read(pg_conn, org_id, member_id)
    candidate = before['lesson_candidates'][0]
    memory.accept_personal_lesson(pg_conn, org_id, member_id, candidate['pattern_key'])
    assert len(read(pg_conn, org_id, member_id)['personal_lessons']) == 1

    record_outcome(
        pg_conn, first, outcome_status='failed',
        summary='Corrected after later review', evidence=[],
    )
    pg_conn.execute(
        'UPDATE decision_records SET outcome_checked_at=%s WHERE id=%s',
        (datetime(2026,9,1,tzinfo=timezone.utc), first),
    )

    corrected = read(pg_conn, org_id, member_id)
    assert corrected['personal_lessons'] == []
    assert len(corrected['stale_personal_lessons']) == 1
    assert len(corrected['lesson_candidates']) == 1
    assert corrected['lesson_candidates'][0]['pattern_key'] != candidate['pattern_key']


def test_reopened_risk_persistence_age_starts_with_current_episode(
    pg_conn, org_id, member_id,
):
    pid = project(pg_conn, org_id, 'Recently reopened risk')
    upsert_risk_from_candidate(pg_conn, pid, 'recent-reopen', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'opened', datetime(2026,1,1,tzinfo=timezone.utc))
    resolve_risk(
        pg_conn, pid, 'recent-reopen',
        resolution_evidence=[{'decision_id': 'synthetic-resolution'}],
        resolved_by='pm@example.com',
    )
    _set_risk_event_time(pg_conn, pid, 'resolved', datetime(2026,9,1,tzinfo=timezone.utc))
    upsert_risk_from_candidate(pg_conn, pid, 'recent-reopen', RISK, None)
    _set_risk_event_time(pg_conn, pid, 'reopened', datetime(2026,10,1,tzinfo=timezone.utc))

    report = read(pg_conn, org_id, member_id)
    kinds = {p['kind'] for p in report['risk_patterns']}
    assert 'reopened_risk' in kinds
    assert 'persistent_risk' not in kinds
    reopened = next(p for p in report['risk_patterns'] if p['kind'] == 'reopened_risk')
    assert reopened['age_days'] == 6
    assert reopened['episode_started_at'] == datetime(2026,10,1,tzinfo=timezone.utc)


def test_bounded_memory_keeps_unresolved_findings_and_supporting_ids():
    report = {
        'personal_lessons': [],
        'patterns': [{
            'project_name': 'Alpha',
            'headline': 'Repeated date revisions',
            'citations': [{'id': 'p1', 'decision_id': 'd1'}],
        }],
        'connections': [],
        'risk_patterns': [{
            'project_name': 'Beta',
            'headline': 'Risk reopened after a recorded resolution',
            'events': [{'id': 9}],
        }],
        'outcome_patterns': [{
            'target_type': 'task',
            'field': 'due_date',
            'sample_count': 3,
            'project_count': 2,
            'outcomes': {'achieved': 1, 'improving': 0, 'mixed': 1, 'failed': 1},
            'citations': [{'decision_id': 'd2'}],
        }],
        'stale_outcome_count': 0,
        'old_finding_count': 1,
        'old_findings': [{
            'id': 'f1',
            'headline': 'Dependency remains unresolved',
            'age_days': 75,
            'needs_confirmation': False,
        }],
    }

    block = memory.format_memory_context(report)
    assert 'proposal:p1 decision:d1' in block
    assert 'risk events: 9' in block
    assert 'decisions: d2' in block
    assert 'finding:f1 Dependency remains unresolved' in block


def test_multi_proposal_decision_is_unique_and_every_link_checks_evidence(pg_conn, org_id, member_id):
    pid, source, ids, _ = history(pg_conn, org_id)
    did = create_decision(pg_conn, org_id=org_id, project_id=pid,
                          decision_text='Joint approval', evidence_refs=[{'message_id': source}],
                          linked_change_proposal_ids=ids)
    rows = pg_conn.execute(memory.LINKED_DECISIONS_SQL, memory.linked_decision_params(org_id, ids)).fetchall()
    assert len(rows) == 4
    assert sum(str(row['id']) == did for row in rows) == 1
    assert read(pg_conn, org_id, member_id)['approval_count'] == 3
    pg_conn.execute('UPDATE decision_records SET outcome_evidence=%s::jsonb WHERE id=%s',
                    (json.dumps([{'message_id': str(uuid4())}]), did))
    # A joint decision's unreadable evidence must hide every proposal it approves.
    assert read(pg_conn, org_id, member_id)['approval_count'] == 0


def test_proposal_key_index_handles_empty_and_malformed_links(pg_conn):
    for value in (None, {}, [], [None, {'id': 'nested'}, 123]):
        assert pg_conn.execute('SELECT decision_proposal_keys(%s::jsonb) AS keys',
                               (json.dumps(value),)).fetchone()['keys'] == []
    assert pg_conn.execute('SELECT decision_proposal_keys(%s::jsonb) AS keys',
                           (json.dumps(['a', 'b', None]),)).fetchone()['keys'] == ['a', 'b']
