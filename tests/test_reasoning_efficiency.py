"""Accuracy-preserving reuse and opt-in routing; all inference is scripted."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json

import pytest

from pmo_agents import portfolio_reasoning as pr, reasoning_revisions as revisions, source_facts
from pmo_agents.config import settings
from pmo_agents.evidence_extraction.tools import ExtractionContext, EvidenceSegment, dispatch_tool_call, normalize_text
from pmo_agents.llm_client import CountingLLMClient
from pmo_agents.llm_usage import AIUsageLimitError
from pmo_agents.reasoning_retrieval import rank_facts
from tests.fixtures.portfolio_fixtures import seed_project
from tests.test_portfolio_reasoning import Model, _message, _label, _insight, _owner, portfolio, ORION

NOW = datetime(2026, 10, 8, 12, tzinfo=timezone.utc)


def test_unchanged_pass_does_not_construct_history(pg_conn, org_id, portfolio, monkeypatch):
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    monkeypatch.setattr(pr, '_pass_inputs', lambda *a: pytest.fail('history rebuilt'))
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(minutes=30)) == {'skipped': 'unchanged'}
    assert len(model.turns) == 1


@pytest.mark.parametrize('change', ['body', 'revoke', 'project', 'review', 'membership'])
def test_changes_invalidate_before_history_reuse(pg_conn, org_id, portfolio, monkeypatch, change):
    owner = _owner(pg_conn, org_id)
    mid = _message(pg_conn, org_id, 'Private assignment.', portfolio[0], owner=owner)
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, owner, llm_client=model, now=NOW)
    before = revisions.read(pg_conn, org_id)
    if change == 'body':
        pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', ('Corrected assignment.', mid))
    elif change == 'revoke':
        pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    elif change == 'project':
        pg_conn.execute("UPDATE projects SET target_completion_date='2026-10-09' WHERE id=%s", (portfolio[0],))
    elif change == 'review':
        pg_conn.execute("INSERT INTO longitudinal_personal_lesson_reviews(org_id,user_id,semantic_key,pattern_key,action,content) VALUES (%s,%s,'lesson',%s,'accepted','Reviewed assignment lesson')", (org_id, owner, 'a'*64))
    else:
        pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false WHERE org_id=%s AND user_id=%s', (org_id, owner))
    assert revisions.read(pg_conn, org_id) > before
    calls = []
    real = pr._pass_inputs
    def inputs(*args):
        calls.append(True)
        return real(*args)
    monkeypatch.setattr(pr, '_pass_inputs', inputs)
    pr.run_pass(pg_conn, org_id, owner, llm_client=model, now=NOW + timedelta(minutes=30))
    assert calls  # Even when the full content fingerprint ultimately permits a model skip.


def test_daily_time_boundary_and_force_bypass_cheap_reuse(pg_conn, org_id, portfolio, monkeypatch):
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    calls, real = [], pr._pass_inputs
    def inputs(*a):
        calls.append(True)
        return real(*a)
    monkeypatch.setattr(pr, '_pass_inputs', inputs)
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(days=1))
    assert calls
    calls.clear()
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(days=1), force=True)
    assert calls and len(model.turns) == 2


def test_change_during_inference_is_not_marked_consumed(pg_conn, org_id, portfolio):
    mid = _message(pg_conn, org_id, 'Original assignment.', portfolio[0])
    def answer(t):
        pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', ('Corrected assignment.', mid))
        return []
    pr.run_pass(pg_conn, org_id, llm_client=Model(answer), now=NOW)
    from pmo_agents import agent_config
    state = agent_config.get_config(pg_conn, pr.AGENT, 'state:org', org_id)
    assert state['reuse'] is None
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(minutes=1))
    assert 'Corrected assignment.' in {e['text'] for e in model.turns[0]['evidence']}


def test_metadata_noop_does_not_invalidate_and_other_org_is_isolated(pg_conn, org_id, portfolio):
    before = revisions.read(pg_conn, org_id)
    pg_conn.execute('UPDATE projects SET project_name=project_name WHERE id=%s', (portfolio[0],))
    assert revisions.read(pg_conn, org_id) == before
    other = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()['id'])
    before = revisions.read(pg_conn, org_id)
    _message(pg_conn, other, 'Other org note.')
    assert revisions.read(pg_conn, org_id) == before


def _fact(conn, org, project, body, owner=None, kind='assignment'):
    mid = _message(conn, org, body, project, owner=owner)
    result = source_facts.record(conn, org_id=org, project_id=project, message_id=mid, kind=kind, quote=body)
    return mid, result['fact_key']


def test_extraction_fact_reaches_portfolio_without_an_extra_inference(pg_conn, org_id, portfolio):
    body = 'Vega depends on Orion delivery for its launch.'
    mid = _message(pg_conn, org_id, body, portfolio[0])
    ctx = ExtractionContext(org_id, portfolio[0], 'evidence_extraction', normalize_text(body), {}, {},
                            segments=[EvidenceSegment(normalize_text(body), {}, mid)])
    result = dispatch_tool_call(pg_conn, ctx, 'record_portfolio_fact', {'kind': 'dependency', 'excerpt': body})
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert len(model.turns) == 1
    [fact] = model.turns[0]['facts_you_remember']
    assert fact['key'] == result['fact_key'] and fact['statement'] == body and fact['sources'] == [_label(model.turns[0], body)]


@pytest.mark.parametrize('invalid', ['paraphrase', 'long', 'revoked', 'foreign_project'])
def test_source_fact_requires_current_bounded_support(pg_conn, org_id, portfolio, invalid):
    mid = _message(pg_conn, org_id, 'Vega depends on Orion.', portfolio[0])
    quote, project = 'Vega depends on Orion.', portfolio[0]
    if invalid == 'paraphrase': quote = 'Orion supports Vega.'
    if invalid == 'long': quote = 'x'*301
    if invalid == 'revoked': pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    if invalid == 'foreign_project': project = '00000000-0000-0000-0000-000000000000'
    assert 'error' in source_facts.record(pg_conn, org_id=org_id, project_id=project, message_id=mid, kind='dependency', quote=quote)
    assert not pg_conn.execute('SELECT 1 FROM portfolio_facts WHERE org_id=%s', (org_id,)).fetchone()


def test_source_fact_replay_unions_projects_and_does_not_resurrect_corrections(pg_conn, org_id, portfolio):
    body = 'Vega depends on Orion.'
    mid, key = _fact(pg_conn, org_id, portfolio[0], body, kind='dependency')
    source_facts.record(pg_conn, org_id=org_id, project_id=portfolio[1], message_id=mid, kind='dependency', quote=body)
    [row] = pg_conn.execute('SELECT * FROM portfolio_facts WHERE org_id=%s', (org_id,)).fetchall()
    assert set(row['project_ids']) == set(portfolio)
    pg_conn.execute("UPDATE portfolio_facts SET status='retired' WHERE id=%s", (row['id'],))
    assert source_facts.record(pg_conn, org_id=org_id, project_id=portfolio[0], message_id=mid, kind='dependency', quote=body)['audiences_written'] == 0
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_facts WHERE fact_key=%s', (key,)).fetchone()['n'] == 1


def test_same_id_edit_retires_extracted_quote_and_private_fact_stays_private(pg_conn, org_id, portfolio):
    owner = _owner(pg_conn, org_id)
    mid, key = _fact(pg_conn, org_id, portfolio[0], 'Vega belongs to Dana.', owner=owner)
    org_model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=org_model, now=NOW)
    assert org_model.turns[0]['facts_you_remember'] == []
    member_model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, owner, llm_client=member_model, now=NOW)
    assert member_model.turns[0]['facts_you_remember'][0]['key'] == key
    pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', ('Vega belongs to Lee.', mid))
    pr.run_pass(pg_conn, org_id, owner, llm_client=member_model, now=NOW + timedelta(minutes=10))
    assert member_model.turns[-1]['facts_you_remember'] == []
    assert pg_conn.execute('SELECT status FROM portfolio_facts WHERE fact_key=%s', (key,)).fetchone()['status'] == 'retired'


def test_model_cannot_rewrite_an_extracted_quote(pg_conn, org_id, portfolio):
    _, key = _fact(pg_conn, org_id, portfolio[0], 'Vega belongs to Dana.')
    model = Model(lambda t: {'insights': [], 'remember': [{'key': key, 'kind': 'assignment', 'statement': 'Vega belongs to Lee.', 'evidence': [t['evidence'][0]['label']]}]})
    out = pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert out['facts_dropped'] == 1 and out['facts_updated'] == 0


def test_anchored_concern_survives_paraphrase_and_review(pg_conn, org_id, portfolio):
    body = 'Vega launch requires Orion delivery.'
    _, key = _fact(pg_conn, org_id, portfolio[0], body, kind='dependency')
    def report(t, suffix):
        return [{**_insight('key-'+suffix, _label(t, body), headline='Launch warning '+suffix),
                 'why': 'A differently worded explanation '+suffix, 'action': 'Confirm '+suffix, 'concern_fact': key}]
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: report(t, 'one')), now=NOW)
    row = pg_conn.execute('SELECT id,first_observed_at FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: report(t, 'two')), now=NOW + timedelta(hours=1), force=True)
    [same] = pg_conn.execute('SELECT id,first_observed_at,headline FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchall()
    assert same['id'] == row['id'] and same['first_observed_at'] == row['first_observed_at'] and same['headline'].endswith('two')
    pg_conn.execute("UPDATE portfolio_findings SET status='dismissed' WHERE id=%s", (row['id'],))
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: report(t, 'three')), now=NOW + timedelta(hours=2), force=True)
    assert out['open'] == 0 and pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()['n'] == 1
    new = _message(pg_conn, org_id, 'Orion is delayed further.', portfolio[1])
    def changed(t):
        item = report(t, 'four')[0]
        item['evidence'].append(_label(t, 'Orion is delayed further.'))
        return [item]
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(changed), now=NOW + timedelta(hours=3))
    assert out['open'] == 1
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()['n'] == 2


def test_distinct_obligations_are_not_merged_and_invented_anchor_is_rejected(pg_conn, org_id, portfolio):
    bodies = ['Vega cutover needs Orion.', 'Vega audit needs Orion.']
    keys = [_fact(pg_conn, org_id, portfolio[0], b, kind='commitment')[1] for b in bodies]
    model = Model(lambda t: [{**_insight('k'+str(i), _label(t, b), headline=b), 'concern_fact': key} for i, (b,key) in enumerate(zip(bodies, keys))] + [{**_insight('bad', _label(t, bodies[0])), 'concern_fact': 'invented'}])
    out = pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert out['open'] == 2 and out['dropped'] == 1


def test_neighbor_commitment_is_retrieved_before_unrelated_recency():
    rows = [{'fact_key':'dep', 'kind':'dependency', 'project_ids':['a','b'], 'statement':'A needs B'},
            {'fact_key':'b-date','kind':'commitment','project_ids':['b'],'statement':'Delivery promised to customer'},
            {'fact_key':'noise','kind':'other','project_ids':['c'],'statement':'Warehouse count'}]
    result = rank_facts(rows, set(), [{'body':'Alpha changed', 'projects':['Alpha']}], {'a':'Alpha','b':'Beta','c':'Other'}, 2)
    assert [r['fact_key'] for r in result[:2]] == ['dep','b-date']
    assert len({r['fact_key'] for r in result}) == len(result)


class RoutedFake(Model):
    def __init__(self, report, state=None, model='main'):
        super().__init__(report)
        self.state = state if state is not None else []
        self.model = model
    def with_model(self, model): return RoutedFake(self.report, self.state, model)
    def send(self, system, messages, tools):
        self.state.append(self.model)
        old = self.report
        self.report = lambda t: old(t, self.model)
        try: return super().send(system, messages, tools)
        finally: self.report = old


def _simple(conn, org):
    pid = seed_project(conn, org, 'Solo', status='finalized')
    _fact(conn, org, pid, 'Solo coordinator is Dana.')
    return pid


def test_fast_cascade_escalates_before_any_write(pg_conn, org_id, monkeypatch):
    _simple(pg_conn, org_id)
    monkeypatch.setattr(settings, 'ai_portfolio_fast_model', 'simulated:fast')
    fake = RoutedFake(lambda t, m: [_insight('risk', t['evidence'][0]['label'])] if m == 'simulated:fast' else [])
    meter = CountingLLMClient(fake).with_call_limit(2)
    out = pr.run_pass(pg_conn, org_id, llm_client=meter, now=NOW)
    assert out['open'] == 0 and fake.state == ['simulated:fast', 'main']
    assert meter.usage['by_stage']['portfolio_fast']['calls'] == 1
    assert meter.usage['by_stage']['portfolio_reasoning']['calls'] == 1


def test_fast_cascade_cannot_spend_beyond_cap_or_save_partial_result(pg_conn, org_id, monkeypatch):
    _simple(pg_conn, org_id)
    monkeypatch.setattr(settings, 'ai_portfolio_fast_model', 'simulated:fast')
    fake = RoutedFake(lambda t, m: [_insight('risk', t['evidence'][0]['label'])])
    meter = CountingLLMClient(fake).with_call_limit(1)
    with pytest.raises(AIUsageLimitError): pr.run_pass(pg_conn, org_id, llm_client=meter, now=NOW)
    assert fake.state == ['simulated:fast'] and meter.calls == 1
    assert not pg_conn.execute('SELECT 1 FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()


def test_fast_uneventful_pass_is_one_call_but_default_is_main(pg_conn, org_id, monkeypatch):
    _simple(pg_conn, org_id)
    fake = RoutedFake(lambda t, m: [])
    pr.run_pass(pg_conn, org_id, llm_client=fake, now=NOW)
    assert fake.state == ['main']
    monkeypatch.setattr(settings, 'ai_portfolio_fast_model', 'simulated:fast')
    fake.state.clear()
    pr.run_pass(pg_conn, org_id, llm_client=fake, now=NOW, force=True)
    # A repeated (already seen) source is deliberately ineligible for first-pass fast routing.
    assert fake.state == ['main']


@pytest.mark.parametrize('body', ['Solo coordinator is not Dana.', 'Solo coordinator is Dana if approved.', 'Solo budget is at risk.'])
def test_ambiguity_and_high_impact_stay_on_main(pg_conn, org_id, monkeypatch, body):
    pid = seed_project(pg_conn, org_id, 'Solo', status='finalized')
    _fact(pg_conn, org_id, pid, body)
    monkeypatch.setattr(settings, 'ai_portfolio_fast_model', 'simulated:fast')
    fake = RoutedFake(lambda t, m: [])
    pr.run_pass(pg_conn, org_id, llm_client=fake, now=NOW)
    assert fake.state == ['main']


def test_call_cap_is_shared_by_model_views_and_atomic():
    fake = RoutedFake(lambda t, m: [])
    # This fake expects request blocks, so use a minimal provider stub for concurrent calls.
    from pmo_agents.llm_client import LLMTurnResult
    class Stub:
        def send(self, *a, **kw): return LLMTurnResult('', [], 'end_turn', [])
    meter = CountingLLMClient(Stub()).with_call_limit(3)
    views = [meter.with_stage('classification'), meter.with_stage('portfolio_reasoning')]
    def call(i):
        try: views[i%2].send('', [], []); return True
        except AIUsageLimitError: return False
    with ThreadPoolExecutor(max_workers=8) as pool: outcomes = list(pool.map(call, range(20)))
    assert sum(outcomes) == meter.calls == 3


def test_fact_body_reference_is_lossless_and_partial_quotes_never_remove_text():
    from pmo_agents.reasoning_payload import compact_evidence, expand_evidence
    text = 'An explicit assignment with its entire supporting explanation. ' * 4
    original = [{'label':'E1','text':text,'author':'Dana','projects':['Solo']}, {'label':'E2','text':text,'author':'Lee','projects':['Other']}]
    facts = [{'key':'source:known','statement':text}]
    a,b = compact_evidence(original[:1],original[1:],facts)
    assert all(r['text_fact_ref'] == 'source:known' for r in a+b)
    assert expand_evidence(a+b,facts) == original
    partial = [{'key':'partial','statement':text[:200]}]
    a,b = compact_evidence(original[:1],original[1:],partial)
    assert a[0]['text'] == text and b[0]['text_ref'] == 'E1'
    assert expand_evidence(a+b,partial) == original


def test_finding_keeps_fact_source_version_and_is_hidden_after_same_id_edit(pg_conn, org_id, portfolio):
    from pmo_agents.portfolio_intelligence.evidence_chain import item_readers
    from pmo_agents.source_access import evidence_readers
    body = 'Vega launch requires Orion.'
    mid,key = _fact(pg_conn, org_id, portfolio[0], body, kind='dependency')
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [{**_insight('k',_label(t,body)), 'concern_fact':key}]), now=NOW)
    finding = pg_conn.execute('SELECT id,evidence_refs FROM portfolio_findings WHERE org_id=%s', (org_id,)).fetchone()
    assert evidence_readers(pg_conn, org_id, finding['evidence_refs']) is None
    pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', ('Vega no longer needs Orion.',mid))
    assert evidence_readers(pg_conn, org_id, finding['evidence_refs']) == frozenset()
    assert item_readers(pg_conn, org_id, [('finding',str(finding['id']))])[('finding',str(finding['id']))] == frozenset()
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: []), now=NOW + timedelta(minutes=10))
    assert out['lost_evidence'] == 1


def test_unchanged_scans_are_allowed_when_call_allowance_is_zero(pg_conn, org_id, portfolio):
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: []), now=NOW)
    meter = CountingLLMClient(Model(lambda t: pytest.fail('paid inference attempted')))
    out = pr.run_all(pg_conn, org_id, llm_client=meter, now=NOW + timedelta(minutes=1), max_calls=0)
    assert out['passes']['org'] == {'skipped':'unchanged'} and not out['errors'] and meter.calls == 0


def test_priority_reason_tunes_ranking_but_truth_reports_never_erase_obligations(pg_conn, org_id, member_id):
    from pmo_agents import result_feedback
    from pmo_agents.portfolio_intelligence import calibration
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from tests.test_attention_calibration import findings
    ids = findings(pg_conn, org_id)
    user = {'id':member_id, 'email':'member@example.invalid'}
    for fid in ids:
        result_feedback.record(pg_conn,org_id,'finding',fid,user,'not_a_priority',None,'Review risk')
    view = AttentionView(pg_conn,org_id,member_id)
    assert calibration.adjustments(pg_conn,org_id,member_id,view._visible) == {'shared_risk':-4}
    assert pg_conn.execute("SELECT count(*) n FROM portfolio_findings WHERE org_id=%s AND status='open'", (org_id,)).fetchone()['n'] == 5
    result_feedback.record(pg_conn,org_id,'finding',ids[0],user,'wrong',None,'Review risk')
    assert not calibration.adjustments(pg_conn,org_id,member_id,view._visible)
    calibration.record(pg_conn,org_id,member_id,view.item('finding',ids[0]),1)
    result_feedback.record(pg_conn,org_id,'finding',ids[0],user,'already_handled',None,'Review risk')
    assert pg_conn.execute('SELECT usefulness,feedback_origin FROM attention_feedback WHERE item_id=%s', (ids[0],)).fetchone() == {'usefulness':1,'feedback_origin':'helpfulness'}
    calibration.configure(pg_conn,org_id,member_id,'disable')
    result_feedback.record(pg_conn,org_id,'finding',ids[0],user,'not_relevant',None,'Review risk')
    assert not calibration.adjustments(pg_conn,org_id,member_id,view._visible)


def test_private_claim_change_changes_own_fingerprint():
    inputs = {'tracked_view':[], 'facts':[], 'claims':[], 'reviewed_memory':'',
              'context':{'longitudinal_memory':'','deadline_review_date':None}}
    base = pr._fingerprint(inputs,{}, {},{}, {})
    changed = pr._fingerprint({**inputs,'claims':[{'_everyone':False,'says':'owner: Dana'}]}, {},{}, {},{})
    assert changed[0] != base[0] and changed[1] == base[1]


def test_identical_wording_can_represent_two_distinct_anchored_obligations(pg_conn, org_id, portfolio):
    bodies = ['Vega cutover needs Orion.', 'Vega audit needs Orion.']
    keys = [_fact(pg_conn, org_id, portfolio[0], b, kind='commitment')[1] for b in bodies]
    model = Model(lambda t: [{**_insight('k'+str(i), _label(t,b)), 'concern_fact':key}
                             for i,(b,key) in enumerate(zip(bodies,keys))])
    out = pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert out['open'] == 2 and out['dropped'] == 0


def test_closed_obligation_does_not_reappear_when_its_source_ages_out_of_prompt(pg_conn, org_id, portfolio):
    body = 'Vega launch requires Orion.'
    _,key = _fact(pg_conn, org_id, portfolio[0], body, kind='commitment')
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [{**_insight('k',_label(t,body)), 'concern_fact':key}]), now=NOW)
    pg_conn.execute("UPDATE portfolio_findings SET status='dismissed' WHERE org_id=%s", (org_id,))
    out = pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: [{**_insight('changed-words'), 'concern_fact':key}]), now=NOW+timedelta(hours=1),force=True)
    assert out['open'] == 0 and out['dropped'] == 1


def test_future_history_boundary_expires_reuse_within_same_day(pg_conn, org_id, portfolio):
    future = NOW + timedelta(hours=2)
    pg_conn.execute("INSERT INTO decision_records(org_id,project_id,decision_text,actor,decided_at) VALUES (%s,%s,'Scheduled review','test',%s)", (org_id,portfolio[0],future))
    assert revisions.next_boundary(pg_conn,org_id,NOW) == future
    cache = {'reuse':revisions.stamp(5,NOW,'org',NOW.isoformat(),'p',future)}
    assert revisions.reusable(cache,5,NOW+timedelta(hours=1),'p')
    assert not revisions.reusable(cache,5,future,'p')


def test_fast_uneventful_first_pass_finishes_without_main_call(pg_conn, org_id, monkeypatch):
    _simple(pg_conn, org_id)
    monkeypatch.setattr(settings,'ai_portfolio_fast_model','simulated:fast')
    fake = RoutedFake(lambda t,m: [])
    meter = CountingLLMClient(fake).with_call_limit(1)
    out = pr.run_pass(pg_conn,org_id,llm_client=meter,now=NOW)
    assert out['open'] == 0 and fake.state == ['simulated:fast'] and meter.calls == 1


def test_older_raw_history_disqualifies_fast_even_without_recorded_facts(pg_conn, org_id, monkeypatch):
    _message(pg_conn,org_id,'There is an earlier unrecorded obligation.')
    pr.run_pass(pg_conn,org_id,llm_client=Model(lambda t: []),now=NOW)
    _simple(pg_conn,org_id)
    monkeypatch.setattr(settings,'ai_portfolio_fast_model','simulated:fast')
    fake = RoutedFake(lambda t,m: [])
    pr.run_pass(pg_conn,org_id,llm_client=fake,now=NOW)
    assert fake.state == ['main']


def test_unchanged_quote_can_be_freshly_extracted_after_body_version_change(pg_conn,org_id,portfolio):
    body = 'Vega launch requires Orion.'
    mid,key = _fact(pg_conn,org_id,portfolio[0],body,kind='dependency')
    pg_conn.execute('UPDATE inbox_messages SET body=%s WHERE id=%s', (body+' Additional progress information.',mid))
    pr.run_pass(pg_conn,org_id,llm_client=Model(lambda t: []),now=NOW)
    out = source_facts.record(pg_conn,org_id=org_id,project_id=portfolio[0],message_id=mid,kind='dependency',quote=body)
    assert out['audiences_written'] == 1 and out['fact_key'] == key
    rows = pg_conn.execute('SELECT status,evidence_refs FROM portfolio_facts WHERE fact_key=%s', (key,)).fetchall()
    assert len(rows)==2 and {r['status'] for r in rows}=={'active','retired'}
    active = next(r for r in rows if r['status']=='active')
    assert active['evidence_refs'][0]['source_body_hash']==source_facts.body_hash(body+' Additional progress information.')
    # A later semantic correction cannot be undone by a replay of the old quote.
    pg_conn.execute("UPDATE portfolio_facts SET status='retired',retired_reason='forgotten: dependency removed' WHERE fact_key=%s AND status='active'", (key,))
    assert source_facts.record(pg_conn,org_id=org_id,project_id=portfolio[0],message_id=mid,kind='dependency',quote=body)['audiences_written']==0


def test_pending_outcome_age_expires_reuse_within_same_day(pg_conn, org_id, portfolio):
    from pmo_agents import agent_config
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_shared_memory

    boundary = NOW + timedelta(hours=2)
    pg_conn.execute(
        """INSERT INTO decision_records
           (org_id,project_id,decision_text,actor,decided_at,applied_change,outcome_status)
           VALUES (%s,%s,'Review delivery follow-through','test',%s,%s::jsonb,'pending')""",
        (org_id, portfolio[0], boundary - timedelta(days=30),
         json.dumps({'target_type': 'project', 'field': 'target_completion_date'})),
    )
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert build_shared_memory(pg_conn, org_id, as_of=NOW)['stale_outcome_count'] == 0
    cache = agent_config.get_config(pg_conn, pr.AGENT, 'state:org', org_id)
    assert datetime.fromisoformat(cache['reuse']['until']) == boundary
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(hours=1)) == {'skipped': 'unchanged'}
    pr.run_pass(pg_conn, org_id, llm_client=model, now=boundary)
    assert len(model.turns) == 2
    assert 'pending at least 30 days' in model.turns[-1]['longitudinal_memory']


def test_future_recorded_outcome_expires_reuse_when_cohort_becomes_visible(pg_conn, org_id, portfolio):
    from pmo_agents import agent_config
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_shared_memory

    boundary = NOW + timedelta(hours=2)
    for project, checked_at in zip((portfolio[0], portfolio[1], portfolio[0]),
                                   (NOW - timedelta(days=90), NOW - timedelta(days=60), boundary)):
        pg_conn.execute(
            """INSERT INTO decision_records
               (org_id,project_id,decision_text,actor,decided_at,applied_change,
                outcome_status,outcome_checked_at,outcome_summary)
               VALUES (%s,%s,'Reviewed delivery change','test',%s,%s::jsonb,'achieved',%s,'Delivered')""",
            (org_id, project, NOW - timedelta(days=120),
             json.dumps({'target_type': 'project', 'field': 'target_completion_date'}), checked_at),
        )
    model = Model(lambda t: [])
    pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW)
    assert build_shared_memory(pg_conn, org_id, as_of=NOW)['outcome_patterns'] == []
    cache = agent_config.get_config(pg_conn, pr.AGENT, 'state:org', org_id)
    assert datetime.fromisoformat(cache['reuse']['until']) == boundary
    assert pr.run_pass(pg_conn, org_id, llm_client=model, now=NOW + timedelta(hours=1)) == {'skipped': 'unchanged'}
    pr.run_pass(pg_conn, org_id, llm_client=model, now=boundary)
    assert len(model.turns) == 2
    assert '3 recorded outcomes across 2 projects' in model.turns[-1]['longitudinal_memory']
