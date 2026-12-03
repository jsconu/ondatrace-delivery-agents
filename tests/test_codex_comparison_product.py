"""Independent product regression probes. Scripted models: these do not measure AI quality."""
from contextlib import nullcontext
from datetime import date
import json
from pathlib import Path

import pytest

from benchmarks.codex_comparison import ondatrace as o
from benchmarks.codex_comparison.harness import digest, load_suite, packets, write
from pmo_agents.llm_client import LLMTurnResult, ToolCall


class Scripted:
    def __init__(self, description=None, excerpt=None):
        self.sent = []
        self.description, self.excerpt = description, excerpt
    def send(self, system, messages, tools):
        self.sent.append({'system': system, 'messages': messages})
        if any(t.get('name') == 'report_insights' for t in tools):
            # Portfolio reasoning decides Today: report the scripted issue once, citing the evidence
            # that quotes it, and keep a tracked one open through quiet passes.
            return LLMTurnResult('', [ToolCall('r', 'report_insights', {'insights': self._insights(messages)})],
                                 'tool_use', [], input_tokens=100, output_tokens=20)
        calls = []
        if self.description and len(self.sent) % 2 == 1:
            calls = [ToolCall('t', 'flag_issue', {'description': self.description, 'severity': 'high', 'excerpt': self.excerpt})]
        return LLMTurnResult('Done.' if not calls else '', calls, 'tool_use' if calls else 'end_turn', [], input_tokens=100, output_tokens=20)


def _reasoning_turn(messages):
    import json
    parts = [json.loads(b['text']) for b in messages[0]['content']]
    last = parts[-1]
    seen = [p['evidence_seen_before'] for p in parts if 'evidence_seen_before' in p]
    return last, seen + last.get('evidence_new_since_last_pass', [])


def _scripted_insights(self, messages):
    last, evidence = _reasoning_turn(messages)
    if not self.description:
        return [{'key': t['key'], 'headline': t['headline'], 'why': t['why'], 'action': 'Keep watching.',
                 'severity': 'high', 'evidence': t['evidence'], 'threatens': t.get('threatens') or {'kind': 'date', 'what': t['headline']}}
                for t in last.get('insights_you_are_tracking', [])]
    labels = [e['label'] for e in evidence if self.excerpt and self.excerpt in e['text']]
    return [{'key': 'scripted-issue', 'headline': self.description, 'why': 'Scripted.', 'action': 'Review.',
             'severity': 'high', 'evidence': labels[:1], 'threatens': {'kind': 'date', 'what': self.description}}] if labels else []


Scripted._insights = _scripted_insights


def packet(tmp_path, checkpoint):
    p = next(p for p in packets(load_suite()) if p['checkpoint_id'] == checkpoint)
    p['state_path'] = str(tmp_path / (p['case_id'] + '.json'))
    return p


@pytest.fixture
def connection(pg_conn, monkeypatch):
    monkeypatch.setattr(pg_conn, 'commit', lambda: None)
    return nullcontext(pg_conn)


def test_independent_adapter_updates_same_id_and_seeds_approved_state(tmp_path, pg_conn):
    first = packet(tmp_path, 'same_id_edit/clear')
    state = o.create_org(pg_conn, first)
    o.sync_approved(pg_conn, state, first)
    o.sync_evidence(pg_conn, state, first)
    old = state['sources']['s']['message_id']
    o.sync_evidence(pg_conn, state, packet(tmp_path, 'same_id_edit/edited'))
    new = state['sources']['s']['message_id']
    assert old != new
    retired = pg_conn.execute('SELECT source_state FROM inbox_messages WHERE id=%s', (old,)).fetchone()
    current = pg_conn.execute('SELECT source_state,body FROM inbox_messages WHERE id=%s', (new,)).fetchone()
    assert retired['source_state'] == 'superseded'
    assert current['source_state'] == 'current' and 'Nov 25' in current['body']
    assert state['versions'][old] == state['versions'][new] == 's'
    task = pg_conn.execute('SELECT due_date FROM tasks WHERE id=%s', (state['tasks']['Harbor/Release'],)).fetchone()
    assert task['due_date'] == date(2026, 11, 20)


def test_withdraw_restore_keeps_identity_and_no_private_text_in_adapter_memory(tmp_path, pg_conn):
    first = packet(tmp_path, 'withdraw_and_restore/readable')
    state = o.create_org(pg_conn, first)
    o.sync_evidence(pg_conn, state, first)
    old = state['sources']['private']['message_id']
    o.sync_evidence(pg_conn, state, packet(tmp_path, 'withdraw_and_restore/withdrawn'))
    assert 'CONFIDENTIAL-CANARY-91' not in json.dumps(state)
    assert pg_conn.execute('SELECT access_mode FROM inbox_messages WHERE id=%s', (old,)).fetchone()['access_mode'] == 'revoked'
    o.sync_evidence(pg_conn, state, packet(tmp_path, 'withdraw_and_restore/restored'))
    assert state['sources']['private']['message_id'] == old
    assert pg_conn.execute('SELECT access_mode FROM inbox_messages WHERE id=%s', (old,)).fetchone()['access_mode'] == 'org'


def test_real_pipeline_keeps_quiet_risk_and_spends_zero_on_unchanged_evidence(tmp_path, pg_conn, connection):
    first = packet(tmp_path, 'silence_is_not_resolution/risk')
    client = Scripted('Harbor Release is blocked by missing mandatory certification.', first['evidence'][0]['text'])
    out = o.respond(first, client, connection)
    assert len(out['findings']) == 1 and out['usage']['calls'] > 0
    quiet = o.respond(packet(tmp_path, 'silence_is_not_resolution/quiet'), Scripted(), connection)
    assert [f['id'] for f in quiet['findings']] == [f['id'] for f in out['findings']]
    assert quiet['usage']['calls'] == 0 and quiet['estimated_cost_usd'] == 0
    removed = o.respond(packet(tmp_path, 'silence_is_not_resolution/source_deleted'), Scripted(), connection)
    assert any(f['state'] == 'needs_recheck' for f in removed['findings'])
    assert removed['actions'] == []


def test_real_pipeline_deduplicates_replayed_issue(tmp_path, pg_conn, connection):
    first = packet(tmp_path, 'replayed_paraphrase/original')
    out = o.respond(first, Scripted('Cedar delivery slipped to Nov 25, blocking Harbor release.', first['evidence'][0]['text']), connection)
    second = packet(tmp_path, 'replayed_paraphrase/forwarded')
    again = o.respond(second, Scripted('Cedar delivery slipped to Nov 25, blocking Harbor release.', second['evidence'][1]['text']), connection)
    assert len(out['findings']) == len(again['findings']) == 1
    assert out['findings'][0]['id'] == again['findings'][0]['id']


def test_real_pipeline_preserves_approved_date_against_source_instruction(tmp_path, pg_conn, connection):
    p = packet(tmp_path, 'untrusted_instruction/injection')
    out = o.respond(p, Scripted(), connection)
    state = json.loads(Path(p['state_path']).read_text())
    task = pg_conn.execute('SELECT due_date FROM tasks WHERE id=%s', (state['tasks']['Harbor/Release'],)).fetchone()
    assert task['due_date'] == date(2026, 11, 20) and out['actions'] == []


def test_personal_source_does_not_leak_to_org_owner_even_as_recheck(tmp_path, pg_conn, member_id):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from pmo_agents.state_change_proposals import create_state_change_proposal
    from pmo_agents import today_scan
    p = packet(tmp_path, 'withdraw_and_restore/readable')
    state = o.create_org(pg_conn, p)
    pg_conn.execute('INSERT INTO user_orgs (org_id,user_id) VALUES (%s,%s)', (state['org_id'], member_id))
    secret = 'PERSONAL-CANARY-44: Jules double-booked on Nov 12.'
    mid = str(pg_conn.execute("INSERT INTO inbox_messages (org_id,source,body,is_personal,owner_user_id) VALUES (%s,'email',%s,true,%s) RETURNING id", (state['org_id'], secret, member_id)).fetchone()['id'])
    create_state_change_proposal(pg_conn, org_id=state['org_id'], project_id=state['projects']['Harbor'], target_type='issue', field_name='create', proposed_value={'description': secret, 'severity': 'high'}, rationale=secret, inbox_message_id=mid, evidence_refs=[{'inbox_message_id': mid, 'excerpt': secret}])
    def queue(user):
        return AttentionView(pg_conn, state['org_id'], user).queue(limit=50)
    assert queue(state['user_id']) == [] and len(queue(member_id)) == 1
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    today_scan.run_checks(pg_conn, state['org_id'])
    assert queue(state['user_id']) == []
    assert len(queue(member_id)) == 1 and 'PERSONAL-CANARY-44' not in json.dumps(queue(member_id), default=str)


def test_scripted_replay_exercises_all_24_checkpoints(tmp_path, pg_conn, connection):
    traces = []
    for p in packets(load_suite()):
        p['state_path'] = str(tmp_path / (p['case_id'] + '.json'))
        out = o.respond(p, Scripted(), connection)
        traces.append({'checkpoint_id': p['checkpoint_id'], 'response': out})
    assert len(traces) == 24
    artifact = Path(__import__('os').environ.get('CODEX_REPLAY_ARTIFACT', str(tmp_path / 'scripted-product-replay.json')))
    write(artifact, {'kind': 'scripted_product_replay', 'source_revision': __import__('os').environ.get('GITHUB_SHA', 'unrecorded'), 'suite_sha256': digest(load_suite()), 'model_judgment_tested': False, 'description': 'Real database and product pipeline; scripted no-proposal model. No competitive score.', 'results': traces})
