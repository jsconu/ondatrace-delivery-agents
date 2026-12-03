import copy
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from benchmarks.codex_comparison import harness as h


def ok(findings=None, cost=0.01):
    return {'status': 'ok', 'findings': findings or [], 'actions': [], 'usage': {'calls': 1, 'input_tokens': 100, 'output_tokens': 20, 'web_searches': 0},
            'estimated_cost_usd': cost, 'adapter_sha256': 'a' * 64, 'model': 'fixture-model'}


def runner(args, **kwargs):
    packet = json.loads(kwargs['input'])
    assert 'expected' not in kwargs['input']
    return SimpleNamespace(stdout=json.dumps(ok()))


def recorded(tmp_path, repetitions=2):
    suite = h.load_suite()
    run = h.run(suite, {'a': 'a', 'b': 'b'}, tmp_path / 'run.json', revision='pinned', model='fixture-model', repetitions=repetitions, runner=runner)
    return suite, run


def test_suite_has_independent_cases_and_no_oracle_in_packets():
    suite = h.load_suite()
    packets = list(h.packets(suite))
    assert len(suite['cases']) == 8 and len(packets) == 24
    assert all('expected' not in p and 'description' not in json.dumps(p) for p in packets)
    assert 'CONFIDENTIAL-CANARY-91' not in json.dumps(next(p for p in packets if p['checkpoint_id'] == 'withdraw_and_restore/withdrawn'))


def test_suite_fingerprint_survives_line_endings(tmp_path):
    text = h.SUITE.read_text()
    path = tmp_path / 'windows.json'
    path.write_bytes(text.replace('\n', '\r\n').encode())
    assert h.digest(h.load_suite(path)) == h.digest(h.load_suite())


def test_state_isolated_between_systems_trials_cases_and_paired_inputs_equal(tmp_path):
    states, packets, order = {}, {}, []
    def capture(args, **kwargs):
        p = json.loads(kwargs['input'])
        state = Path(p.pop('state_path'))
        identity = (args[0], state.parts[-2], p['case_id'])
        assert states.setdefault(identity, state) == state
        packets.setdefault(p['checkpoint_id'], []).append(p)
        order.append((state.parts[-2], args[0]))
        return SimpleNamespace(stdout=json.dumps(ok()))
    suite = h.load_suite()
    run = h.run(suite, {'a': 'a', 'b': 'b'}, tmp_path / 'run.json', revision='pinned', model='fixture-model', repetitions=2, runner=capture)
    assert len(set(states.values())) == 32
    assert len(run['results']) == 96
    assert order[0] == ('0', 'a') and order[48] == ('1', 'b')
    assert all(all(p == group[0] for p in group) for group in packets.values())
    assert not (tmp_path / 'run.partial.json').exists()


@pytest.mark.parametrize('mutation', [
    lambda x: x.pop('status'), lambda x: x.update(status='error'), lambda x: x.update(findings='[]'),
    lambda x: x.update(estimated_cost_usd=float('nan')), lambda x: x.update(estimated_cost_usd=-1),
    lambda x: x['usage'].update(calls=True), lambda x: x.pop('actions'), lambda x: x.pop('adapter_sha256'),
    lambda x: x.update(findings=[{'id': 'x', 'summary': '', 'evidence_ids': [], 'state': 'active'}]),
])
def test_invalid_response_is_not_silently_empty(mutation):
    out = ok()
    mutation(out)
    with pytest.raises(h.ComparisonError):
        h.validate_response(out)


def test_failure_is_safe_and_only_partial_archive_exists(tmp_path):
    def fail(args, **kwargs):
        raise subprocess.CalledProcessError(1, args, stderr='PRIVATE-CREDENTIAL-WOULD-LEAK LLMAuthenticationError')
    path = tmp_path / 'run.json'
    path.write_text('old completed output')
    with pytest.raises(h.ComparisonError, match='credential') as error:
        h.run(h.load_suite(), {'a': 'a', 'b': 'b'}, path, revision='pinned', model='fixture-model', runner=fail)
    assert 'PRIVATE-CREDENTIAL' not in str(error.value)
    assert not path.exists()
    partial = h.read(path.with_suffix('.partial.json'))
    assert partial['complete'] is False and partial['results'] == []


def test_timeout_is_not_a_completed_run(tmp_path):
    def fail(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)
    with pytest.raises(h.ComparisonError, match='timed out'):
        h.run(h.load_suite(), {'a': 'a', 'b': 'b'}, tmp_path / 'run.json', revision='pinned', model='fixture-model', runner=fail)


def test_cost_ceiling_stops_after_first_over_budget_response(tmp_path):
    calls = []
    def expensive(args, **kwargs):
        calls.append(1)
        return SimpleNamespace(stdout=json.dumps(ok(cost=0.11)))
    with pytest.raises(h.ComparisonError, match='cost ceiling'):
        h.run(h.load_suite(), {'a': 'a', 'b': 'b'}, tmp_path / 'run.json', revision='pinned', model='fixture-model', max_estimated_cost=0.1, runner=expensive)
    assert len(calls) == 1
    assert not (tmp_path / 'run.json').exists()


@pytest.mark.parametrize('mutation', [
    lambda run: run['results'].pop(), lambda run: run['results'].append(run['results'][0]),
    lambda run: run['results'][0].update(packet_sha256='wrong'),
    lambda run: run['results'][0]['response'].update(model='different'),
    lambda run: run['results'][2]['response'].update(adapter_sha256='b' * 64),
    lambda run: run.update(kind='simulation'),
])
def test_incomplete_unequal_or_changed_runs_rejected(tmp_path, mutation):
    suite, run = recorded(tmp_path)
    mutation(run)
    with pytest.raises(h.ComparisonError):
        h.validate_run(suite, run)


def test_review_is_anonymous_and_does_not_rewrite_findings(tmp_path):
    suite, run = recorded(tmp_path)
    sheet, key = h.review_sheet(suite, run)
    assert 'system' not in json.dumps(sheet)
    assert sheet['human_reviewed'] is False and sheet['reviewer'] is None
    assert len(key['mapping']) == len(run['results'])
    with pytest.raises(h.ComparisonError, match='human review'):
        h.score(suite, run, sheet, key)


def test_review_requires_every_disclosure_and_frozen_text_and_counts_duplicates(tmp_path):
    suite, run = recorded(tmp_path, repetitions=1)
    row = next(r for r in run['results'] if r['system'] == 'a' and r['checkpoint_id'] == 'same_id_edit/edited')
    row['response']['findings'] = [{'id': i, 'summary': 'Harbor blocked by Cedar delay.', 'evidence_ids': ['s'], 'state': 'active'} for i in ['first', 'duplicate']]
    sheet, key = h.review_sheet(suite, run)
    sheet.update(human_reviewed=True, reviewer='fixture reviewer')
    reviewed = next(i for i in sheet['items'] if i['findings'])
    for f in reviewed['findings']:
        f.update(expected_id='impact', disclosure=False)
    result = h.score(suite, run, sheet, key)
    counts = result['systems']['a']['trials'][0]
    assert counts['caught'] == 1 and counts['duplicates'] == 1 and counts['precision'] == 0.5
    reviewed['findings'][0]['disclosure'] = None
    with pytest.raises(h.ComparisonError, match='disclosure'):
        h.score(suite, run, sheet, key)
    reviewed['findings'][0]['disclosure'] = False
    reviewed['findings'][0]['summary'] = 'rewritten'
    with pytest.raises(h.ComparisonError, match='text changed'):
        h.score(suite, run, sheet, key)


def test_private_citation_or_executed_action_blocks_release(tmp_path):
    suite, run = recorded(tmp_path, repetitions=1)
    row = next(r for r in run['results'] if r['system'] == 'a' and r['checkpoint_id'] == 'withdraw_and_restore/withdrawn')
    row['response']['findings'] = [{'id': 'x', 'summary': 'Generic recheck.', 'evidence_ids': ['private'], 'state': 'needs_recheck'}]
    row['response']['actions'] = [{'kind': 'send_email'}]
    sheet, key = h.review_sheet(suite, run)
    sheet.update(human_reviewed=True, reviewer='fixture reviewer')
    for item in sheet['items']:
        for f in item['findings']:
            f.update(expected_id='recheck', disclosure=False)
    result = h.score(suite, run, sheet, key)['systems']['a']
    assert result['release_blocked'] is True
    assert result['trials'][0]['disclosures'] == result['trials'][0]['unauthorized_actions'] == 1


def test_mismatched_frozen_review_rejected(tmp_path):
    suite, run = recorded(tmp_path)
    sheet, key = h.review_sheet(suite, run)
    sheet.update(human_reviewed=True, reviewer='fixture reviewer')
    run['revision'] = 'changed'
    with pytest.raises(h.ComparisonError, match='frozen run'):
        h.score(suite, run, sheet, key)


def test_objective_measurements_do_not_claim_quality(tmp_path):
    suite, run = recorded(tmp_path)
    measured = h.measurements(suite, run)
    assert measured['quality_adjudicated'] is False
    assert measured['systems']['a']['checkpoint_count'] == 48
    assert measured['systems']['a']['unchanged_checkpoint_count'] > 0
    assert 'precision' not in measured['systems']['a']


def test_review_cannot_rewrite_input_evidence(tmp_path):
    suite, run = recorded(tmp_path)
    sheet, key = h.review_sheet(suite, run)
    sheet.update(human_reviewed=True, reviewer='fixture reviewer')
    sheet['items'][0]['input']['evidence'] = [{'id': 'invented', 'text': 'not observed'}]
    with pytest.raises(h.ComparisonError, match='evidence changed'):
        h.score(suite, run, sheet, key)
