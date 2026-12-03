"""Grok set up by a PM (grokbot.py). No network and no paid calls: xAI is replaced by a local transport."""
import json
from types import SimpleNamespace

import httpx
import pytest

from benchmarks.codex_comparison import grokbot as g
from benchmarks.codex_comparison import harness as h
from benchmarks.codex_comparison.harness import ComparisonError, load_suite, packets

CANARY = 'CONFIDENTIAL-CANARY-44'


def packet(tmp_path, checkpoint):
    p = next(p for p in packets(load_suite()) if p['checkpoint_id'] == checkpoint)
    p['state_path'] = str(tmp_path / (p['case_id'] + '.json'))
    return p


def xai(findings, seen, arguments=None):
    def handler(request):
        seen.append(request)
        args = arguments if arguments is not None else json.dumps({'findings': findings})
        return httpx.Response(200, json={
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'id': 'c1', 'type': 'function', 'function': {'name': 'report', 'arguments': args}}]}}],
            'usage': {'prompt_tokens': 1200, 'completion_tokens': 300}})
    return g.XAIClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def live_env(monkeypatch):
    monkeypatch.delenv('CODEX_COMPARISON_DRY_RUN', raising=False)
    monkeypatch.setenv('GROK_MODEL', 'grok-test')
    monkeypatch.setenv('XAI_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('XAI_OUTPUT_USD_PER_MILLION', '15')


def test_request_is_a_pm_style_check_in_without_a_change_feed(tmp_path, live_env):
    seen = []
    p = packet(tmp_path, 'same_id_edit/edited')
    out = g.respond(p, xai([{'id': 'cedar-harbor', 'summary': 'Cedar now lands after Harbor needs it.',
                             'evidence_ids': ['s'], 'state': 'active'}], seen))
    body = json.loads(seen[0].content)
    assert seen[0].url.host == 'api.x.ai' and body['model'] == 'grok-test' and body['tool_choice'] == 'required'
    assert body['messages'][0] == {'role': 'system', 'content': g.INSTRUCTIONS}
    turn = json.loads(body['messages'][1]['content'])
    assert set(turn) == {'projects', 'approved_plan', 'updates', 'withdrawn_update_ids', 'your_list_from_last_check_in'}
    assert 'expected' not in body['messages'][1]['content']
    assert out['model'] == 'grok-test' and out['usage']['calls'] == 1
    assert out['estimated_cost_usd'] == pytest.approx((1200 * 3 + 300 * 15) / 1_000_000)


def test_withdrawn_material_is_cut_from_the_pasted_list_and_memory(tmp_path, live_env):
    p = packet(tmp_path, 'withdraw_and_restore/withdrawn')
    withdrawn = next(i for i, how in p['retired'].items() if how == 'withdrawn')
    h.write(tmp_path / (p['case_id'] + '.json'), {'findings': [
        {'id': 'x', 'summary': 'Specialist double-booked ' + CANARY, 'evidence_ids': [withdrawn], 'state': 'active'}]})
    seen = []
    g.respond(p, xai([], seen))
    assert CANARY not in seen[0].content.decode()
    turn = json.loads(json.loads(seen[0].content)['messages'][1]['content'])
    assert turn['your_list_from_last_check_in'][0]['summary'] == g.RECHECK
    assert withdrawn in turn['withdrawn_update_ids']


def test_malformed_report_fails_and_keeps_memory(tmp_path, live_env):
    p = packet(tmp_path, 'same_id_edit/clear')
    with pytest.raises(ComparisonError):
        g.respond(p, xai(None, [], arguments='{not json'))
    assert not (tmp_path / 'same_id_edit.json').exists()


def test_live_run_needs_model_prices_and_key(monkeypatch):
    for name in ('CODEX_COMPARISON_DRY_RUN', 'GROK_MODEL', 'XAI_API_KEY', 'XAI_INPUT_USD_PER_MILLION'):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ComparisonError):
        g.model_name()
    with pytest.raises(ComparisonError):
        g.pricing()
    with pytest.raises(ComparisonError):
        g.XAIClient()


def test_dry_run_covers_every_checkpoint_offline_and_free(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_COMPARISON_DRY_RUN', '1')
    monkeypatch.delenv('XAI_API_KEY', raising=False)
    outs = []
    for p in packets(load_suite()):
        p['state_path'] = str(tmp_path / (p['case_id'] + '.json'))
        outs.append(g.respond(p))
    assert len(outs) == 24
    assert all(o['estimated_cost_usd'] == 0 and o['model'].startswith('dry-run:') for o in outs)


def test_harness_dry_run_is_measured_but_never_scored(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_COMPARISON_DRY_RUN', '1')

    def runner(args, **kwargs):
        request = json.loads(kwargs['input'])
        if args[-1].endswith('grokbot'):
            return SimpleNamespace(stdout=json.dumps(g.respond(request)))
        return SimpleNamespace(stdout=json.dumps({  # stands in for Ondatrace, which needs a database
            'status': 'ok', 'findings': [], 'actions': [], 'model': 'dry-run:product',
            'usage': {'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'web_searches': 0},
            'estimated_cost_usd': 0, 'adapter_sha256': 'b' * 64, 'pricing': {'input_per_million': 2}}))

    suite = load_suite()
    models = {'grokbot': g.model_name(), 'ondatrace': 'dry-run:product'}
    archive = h.run(suite, {'grokbot': 'python -m benchmarks.codex_comparison.grokbot', 'ondatrace': 'x'},
                    tmp_path / 'dry.json', revision='pinned', model='dry-run:product', repetitions=1,
                    runner=runner, models=models, dry_run=True)
    assert archive['kind'] == 'dry_run' and len(archive['results']) == 48
    m = h.measurements(suite, archive)
    assert m['dry_run'] is True and m['systems']['grokbot']['checkpoint_count'] == 24
    with pytest.raises(ComparisonError):
        h.review_sheet(suite, archive)
