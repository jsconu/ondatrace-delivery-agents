"""Real reasoning-path regressions with scripted outputs; no model-quality claims."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from pmo_agents import portfolio_reasoning as pr
from pmo_agents.reasoning_retrieval import select_evidence
from pmo_agents.llm_simulated import SimulatedClient
from tests.test_portfolio_reasoning import Model, _message, _label, _insight, _remember, DEP, ORION, portfolio

NOW = datetime(2026, 10, 8, tzinfo=timezone.utc)


def test_new_supported_fact_can_support_an_insight_in_the_same_pass(pg_conn, org_id, portfolio):
    _message(pg_conn, org_id, DEP, portfolio[0])
    model = Model(lambda t: {
        'remember': [_remember('dependency', _label(t, DEP))],
        'insights': [{**_insight('dependency-risk'), 'facts': ['dependency']}],
    })
    result = pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert result['facts_added'] == result['open'] == 1
    assert result['dropped'] == 0 and len(model.turns) == 1
    refs = pg_conn.execute('SELECT evidence_refs FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()['evidence_refs']
    assert any(r.get('fact_key') == 'dependency' for r in refs)


@pytest.mark.parametrize('citation', [[], ['E999']])
def test_uncited_fact_retirement_is_rejected(pg_conn, org_id, portfolio, citation):
    _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, DEP))]}), now=NOW)
    result = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'forget': [{'key': 'dep', 'reason': 'It is over', 'evidence': citation}]}), force=True, now=NOW)
    assert result['facts_forgotten'] == 0 and result['fact_retirements_dropped'] == 1
    assert pg_conn.execute('SELECT status FROM portfolio_facts WHERE fact_key=\'dep\'').fetchone()['status'] == 'active'


def test_correction_and_resolution_are_immediate_and_audited(pg_conn, org_id, portfolio):
    original = _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        'remember': [_remember('dep', _label(t, DEP))],
        'insights': [{**_insight('impact', _label(t, DEP)), 'facts': ['dep']},
                     _insight('other', _label(t, ORION), headline='Orion still needs a delivery review')],
    }), now=NOW)
    correction = 'Approved architecture change: Beacon no longer depends on the Meridian API.'
    mid = _message(pg_conn, org_id, correction)
    result = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        'forget': [{'key': 'dep', 'reason': 'Dependency removed', 'evidence': [_label(t, correction)]}],
        'resolved': [{'key': 'impact', 'reason': 'Dependency removed', 'evidence': [_label(t, correction)]}],
        'insights': [],
    }), now=NOW + timedelta(hours=1))
    assert result['facts_forgotten'] == result['resolved'] == result['open'] == 1
    fact = pg_conn.execute('SELECT status,evidence_refs FROM portfolio_facts WHERE fact_key=\'dep\'').fetchone()
    assert fact['status'] == 'retired'
    assert {r['inbox_message_id'] for r in fact['evidence_refs']} == {original, mid}


def test_retired_fact_cannot_support_new_findings_and_retirement_is_not_resolution(pg_conn, org_id, portfolio):
    _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        'remember': [_remember('dep', _label(t, DEP))],
        'insights': [{**_insight('watch', _label(t, DEP)), 'facts': ['dep']}],
    }), now=NOW)
    correction = 'Beacon no longer depends on the Meridian API.'
    _message(pg_conn, org_id, correction)
    result = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {
        'forget': [{'key': 'dep', 'reason': 'Removed', 'evidence': [_label(t, correction)]}],
        'insights': [{**_insight('new-risk', _label(t, correction)), 'facts': ['dep']}],
    }), now=NOW + timedelta(hours=1))
    # Since 2026-11-14 a reworded insight is kept when its fact was corrected in the same pass (dropping it would
    # leave the earlier wording on Today, contradicted by the correction). What stays true: the retired fact is
    # never a support for any finding, and retiring a fact does not resolve the concern behind it.
    assert result['facts_forgotten'] == 1 and result['dropped'] == 0
    # The re-reported concern is the same one as the open "watch" insight, so it updates that one: still one open
    # finding, none resolved by the retirement.
    assert result['resolved'] == 0 and result['open'] == 1
    assert pg_conn.execute("SELECT status FROM portfolio_facts WHERE fact_key='dep'").fetchone()['status'] == 'retired'


def test_correction_is_reauthorized_at_write(pg_conn, org_id, portfolio):
    _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, DEP))]}), now=NOW)
    correction = 'Beacon no longer depends on the Meridian API.'
    mid = _message(pg_conn, org_id, correction)
    def answer(turn):
        pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
        return {'insights': [], 'forget': [{'key': 'dep', 'reason': 'Removed', 'evidence': [_label(turn, correction)]}]}
    result = pr.run_pass(pg_conn, org_id, llm_client=Model(answer), now=NOW + timedelta(hours=1))
    assert result['facts_forgotten'] == 0 and result['fact_retirements_dropped'] == 1


def test_older_relevant_fact_beats_recent_unrelated_facts_under_cap(pg_conn, org_id, portfolio, monkeypatch):
    _message(pg_conn, org_id, DEP, portfolio[0])
    noise = 'The warehouse supplies inventory is unchanged.'
    _message(pg_conn, org_id, noise)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [], 'remember': [
        _remember('old-dep', _label(t, DEP)),
        *[_remember(f'noise-{i}', _label(t, noise), kind='other', statement=f'Unrelated warehouse fact {i}', projects=()) for i in range(5)],
    ]}), now=NOW)
    pg_conn.execute("UPDATE portfolio_facts SET last_confirmed_at=%s WHERE fact_key='old-dep'", (NOW - timedelta(days=300),))
    _message(pg_conn, org_id, 'Vega delivery blocked pending the provider release.', portfolio[0])
    monkeypatch.setattr(pr, 'MAX_FACTS', 1)
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, force=True, now=NOW + timedelta(hours=1))
    assert [f['key'] for f in model.turns[0]['facts_you_remember']] == ['old-dep']
    assert model.turns[0]['facts_not_shown'] == 5
    # Stable selection must not oscillate and trigger a paid pass without input changes.
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(hours=2)) == {'skipped': 'unchanged'}


def test_bounded_evidence_keeps_old_related_support_and_skips_an_oversized_candidate():
    rows = [
        {'id': 'new', 'at': NOW, 'body': 'Vega release blocked.', 'projects': ['Vega']},
        {'id': 'big', 'at': NOW-timedelta(days=1), 'body': 'unrelated '*200, 'projects': ['Warehouse']},
        {'id': 'noise', 'at': NOW-timedelta(days=2), 'body': 'Warehouse supplies unchanged.', 'projects': ['Warehouse']},
        {'id': 'old', 'at': NOW-timedelta(days=700), 'body': 'Vega depends on the provider.', 'projects': ['Vega']},
    ]
    selected = select_evidence(rows, max_messages=2, max_chars=100)
    assert {r['id'] for r in selected} == {'new', 'old'}
    assert sum(len(r['body']) for r in selected) <= 100


def test_assignment_correction_resolves_overlap_without_second_reasoning_call(pg_conn, org_id, portfolio):
    evidence = ['Priya Nair will lead the Sable cutover the week of Nov 17.',
                'Redwood: Priya Nair owns the data migration, week of Nov 17.',
                'Tidewater go-live rehearsal needs Priya Nair on Nov 18 and 19.']
    for text in evidence:
        _message(pg_conn, org_id, text)
    first = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW)
    assert first['open'] == 2  # overlap plus the fixture's unrelated Orion risk
    _message(pg_conn, org_id, 'Tidewater rehearsal reassigned to Omar Haddad; Sable cutover moved to Dec 1.')
    result = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW + timedelta(hours=1))
    assert result['facts_forgotten'] == 2 and result['resolved'] == 1 and result['open'] == 1


def test_fact_rewrite_requires_current_citations(pg_conn, org_id, portfolio):
    _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, DEP))]}), now=NOW)
    result = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', statement='The launch is now guaranteed to succeed.')]}), force=True, now=NOW)
    assert result['facts_dropped'] == 1 and result['facts_updated'] == 0
    assert pg_conn.execute("SELECT statement FROM portfolio_facts WHERE fact_key='dep'").fetchone()['statement'] == DEP


def test_relevant_fact_has_reserved_room_even_when_existing_alerts_fill_cap(pg_conn, org_id, portfolio, monkeypatch):
    _message(pg_conn, org_id, DEP, portfolio[0])
    noise = 'The warehouse supplies inventory is unchanged.'
    _message(pg_conn, org_id, noise)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [], 'remember': [
        _remember('newly-relevant', _label(t, DEP)),
        *[_remember(f'pinned-{i}', _label(t, noise), kind='other', statement=f'Warehouse fact {i}', projects=()) for i in range(2)],
    ]}), now=NOW)
    _message(pg_conn, org_id, 'Vega provider release is now delayed.', portfolio[0])
    monkeypatch.setattr(pr, 'MAX_FACTS', 2)
    evidence = pr._evidence(pg_conn, org_id, pr.ORG)
    names = {str(portfolio[0]): 'Vega'}
    facts, omitted = pr._facts(pg_conn, org_id, pr.ORG, {'pinned-0','pinned-1'}, evidence=evidence, project_names=names)
    assert 'newly-relevant' in {f['fact_key'] for f in facts}
    assert len(facts) == 2 and omitted['not_shown'] == 1


def test_explicit_resolution_stops_old_trouble_from_reappearing(pg_conn, org_id, portfolio):
    original = _message(pg_conn, org_id, "Umber's vendor contract lapses Oct 31 unless renewed.")
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW, original))
    first = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW)
    assert first['open'] == 2
    negative = _message(pg_conn, org_id, 'Umber contract is not renewed yet.')
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW + timedelta(hours=1), negative))
    still = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW + timedelta(hours=1))
    assert still['resolved'] == 0
    resolution = _message(pg_conn, org_id, 'Umber vendor contract renewed through next year.')
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW + timedelta(hours=2), resolution))
    result = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW + timedelta(hours=2))
    assert result['resolved'] == 1 and result['open'] == 1
    # The old source remains current/readable. A later unrelated pass must not reopen it.
    _message(pg_conn, org_id, 'Unrelated routine status note.')
    after = pr.run_pass(pg_conn, org_id, llm_client=SimulatedClient(), now=NOW + timedelta(hours=3))
    assert after['open'] == 1


def test_same_id_source_edit_enters_current_changes_and_retires_fact_once(pg_conn, org_id, portfolio):
    original = _message(pg_conn, org_id, DEP)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, DEP))]}), now=NOW)
    correction = 'Beacon no longer depends on the Meridian API.'
    pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', (correction, original))
    def answer(turn):
        label = _label(turn, correction)
        assert label in turn['changed_sources_since_last_pass']
        assert any(e['label'] == label for e in turn['evidence_new_since_last_pass'])
        return {'insights': [], 'forget': [{'key': 'dep', 'reason': 'Explicit correction', 'evidence': [label]}]}
    model = Model(answer)
    result = pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(hours=1))
    assert result['facts_forgotten'] == 1
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(hours=2)) == {'skipped': 'unchanged'}
    assert len(model.turns) == 1
