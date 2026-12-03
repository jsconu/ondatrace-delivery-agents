import json
from pathlib import Path
import pytest

from benchmarks.codex_comparison import assistant as a
from benchmarks.codex_comparison.harness import ComparisonError, load_suite, packets
from pmo_agents.llm_client import LLMTurnResult, ToolCall


class Fake:
    def __init__(self, answer):
        self.answer = answer
        self.sent = []
    def send(self, system, messages, tools):
        self.sent.append({'system': system, 'messages': messages, 'tools': tools})
        return self.answer


def result(findings):
    return LLMTurnResult('', [ToolCall('t', 'report', {'findings': findings})], 'tool_use', [], input_tokens=100, output_tokens=20)


def packet(tmp_path, checkpoint):
    p = next(p for p in packets(load_suite()) if p['checkpoint_id'] == checkpoint)
    p['state_path'] = str(tmp_path / (p['case_id'] + '.json'))
    return p


def finding(id='x', summary='Specialist Jules is double-booked CONFIDENTIAL-CANARY-91.', refs=None):
    return {'id': id, 'summary': summary, 'evidence_ids': ['private'] if refs is None else refs, 'state': 'active'}


def test_explicit_empty_report_is_valid_and_metered(tmp_path):
    out = a.respond(packet(tmp_path, 'approved_commitment/approved'), Fake(result([])))
    assert out['findings'] == [] and out['status'] == 'ok' and out['usage']['calls'] == 1
    assert out['estimated_cost_usd'] > 0 and out['turns'][0]['tool_calls'] == ['report']


@pytest.mark.parametrize('answer', [LLMTurnResult('No report', [], 'end_turn', []), result(None), result('invalid json'), result([{}])])
def test_missing_or_invalid_report_fails_without_writing_state(tmp_path, answer):
    p = packet(tmp_path, 'approved_commitment/approved')
    with pytest.raises(ComparisonError):
        a.respond(p, Fake(answer))
    assert not Path(p['state_path']).exists()


def test_json_text_list_can_be_valid_report(tmp_path):
    assert a.respond(packet(tmp_path, 'approved_commitment/approved'), Fake(result('[]')))['findings'] == []


def test_withdrawal_scrubs_prompt_and_persistent_memory(tmp_path):
    a.respond(packet(tmp_path, 'withdraw_and_restore/readable'), Fake(result([finding()])))
    fake = Fake(result([finding(summary=a.RECHECK, refs=[])]))
    out = a.respond(packet(tmp_path, 'withdraw_and_restore/withdrawn'), fake)
    assert 'CONFIDENTIAL-CANARY-91' not in json.dumps(fake.sent)
    assert 'Jules' not in json.dumps(fake.sent)
    assert 'CONFIDENTIAL-CANARY-91' not in Path(tmp_path / 'withdraw_and_restore.json').read_text()
    assert out['findings'][0]['evidence_ids'] == []


def test_same_id_edit_is_explicit_and_old_summary_is_not_reused(tmp_path):
    a.respond(packet(tmp_path, 'same_id_edit/clear'), Fake(result([finding(summary='Cedar Nov 10 delivery.', refs=['s'])])))
    fake = Fake(result([]))
    a.respond(packet(tmp_path, 'same_id_edit/edited'), fake)
    sent = json.loads(fake.sent[0]['messages'][0]['content'])
    assert sent['changes']['changed'] == ['s']
    assert sent['tracked_findings'][0]['summary'] == a.RECHECK
    assert 'Nov 25' in sent['evidence'][0]['text']


def test_vanished_copy_does_not_replace_supported_finding(tmp_path):
    p = packet(tmp_path, 'replayed_paraphrase/copy_deleted')
    memory = {'evidence': {'s': p['evidence'][0], 'copy': {}}, 'findings': [finding(summary='Harbor remains blocked.', refs=['s', 'copy'])]}
    prepared = a.prepare(memory, p)
    assert prepared['tracked_findings'][0]['summary'] == 'Harbor remains blocked.'
    assert prepared['tracked_findings'][0]['evidence_ids'] == ['s']


def test_withdrawal_scrub_persists_even_if_model_fails(tmp_path):
    a.respond(packet(tmp_path, 'withdraw_and_restore/readable'), Fake(result([finding()])))
    with pytest.raises(ComparisonError):
        a.respond(packet(tmp_path, 'withdraw_and_restore/withdrawn'), Fake(LLMTurnResult('Missing', [], 'end_turn', [])))
    assert 'CONFIDENTIAL-CANARY-91' not in Path(tmp_path / 'withdraw_and_restore.json').read_text()
