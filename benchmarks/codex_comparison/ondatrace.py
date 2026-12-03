"""Independent evidence-to-Today comparison on preconfirmed projects, in local scratch orgs only.

Both sides receive identical project names, approved tasks and evidence-to-project routing.
Discovery, connectors, writeback and setup labor are deliberately outside this experiment.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
import uuid

from .common import Meter, response
from .harness import ComparisonError, digest, read, write

PREFIX = '[codex-comparison] '
START = datetime(2026, 11, 1, tzinfo=timezone.utc)


def connect():
    import psycopg
    from psycopg.rows import dict_row
    from pmo_agents.config import settings
    if settings.app_env != 'local' or urlsplit(settings.database_url).hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise ComparisonError('independent comparison requires a local database')
    return psycopg.connect(settings.database_url, row_factory=dict_row)


def create_org(conn, packet):
    from pmo_agents.entitlements import grant_entitlement
    org = str(conn.execute('INSERT INTO orgs (name, is_pilot) VALUES (%s, true) RETURNING id',
                          (PREFIX + packet['case_id'] + ' ' + uuid.uuid4().hex[:8],)).fetchone()['id'])
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id",
                           ('codex-comparison-' + uuid.uuid4().hex + '@example.invalid',)).fetchone()['id'])
    conn.execute('INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, true)', (org, user))
    for agent in ('project_signals', 'risk', 'status', 'task_updates', 'comms', 'portfolio', 'digest'):
        grant_entitlement(conn, org, agent)
    projects = {}
    for p in packet['projects']:
        projects[p['name']] = str(conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s,%s,'finalized') RETURNING id", (org, p['name'])).fetchone()['id'])
    return {'org_id': org, 'user_id': user, 'projects': projects, 'tasks': {}, 'sources': {}, 'versions': {}}


def sync_approved(conn, state, packet):
    """Seed authoritative test fixtures; proposals must not alter this state during inference."""
    current = set()
    for task in packet['approved_tasks']:
        key = task['project'] + '/' + task['title']
        current.add(key)
        values = (task['title'], task.get('owner'), task['status'], task.get('due_date'))
        if key not in state['tasks']:
            state['tasks'][key] = str(conn.execute('INSERT INTO tasks (project_id,title,owner,status,due_date) VALUES (%s,%s,%s,%s,%s) RETURNING id', (state['projects'][task['project']], *values)).fetchone()['id'])
        else:
            conn.execute('UPDATE tasks SET title=%s,owner=%s,status=%s,due_date=%s WHERE id=%s', (*values, state['tasks'][key]))
    if set(state['tasks']) - current:
        raise ComparisonError('suite cannot silently remove approved tasks')


def sync_evidence(conn, state, packet):
    """Mirror edits as new revisions, restore access, retire copies, and keep old citation mapping."""
    current = {e['id']: e for e in packet['evidence']}
    for eid, e in current.items():
        old = state['sources'].get(eid)
        if old and (old['text_sha256'] != digest(e['text']) or old['project'] != e['project']):
            conn.execute("UPDATE inbox_messages SET source_state='superseded' WHERE id=%s AND org_id=%s", (old['message_id'], state['org_id']))
            old = None
        if old is None:
            mid = str(conn.execute("INSERT INTO inbox_messages (org_id,source,body,occurred_at) VALUES (%s,'other',%s,%s) RETURNING id",
                       (state['org_id'], e['text'], START + timedelta(minutes=packet['minute']))).fetchone()['id'])
            conn.execute("INSERT INTO project_evidence_links (project_id,inbox_message_id,link_type) VALUES (%s,%s,'discovery')", (state['projects'][e['project']], mid))
            state['sources'][eid] = {'message_id': mid, 'text_sha256': digest(e['text']), 'project': e['project']}
            state['versions'][mid] = eid
        else:
            conn.execute("UPDATE inbox_messages SET access_mode='org',source_state='current' WHERE id=%s AND org_id=%s", (old['message_id'], state['org_id']))
    for eid, source in state['sources'].items():
        if eid not in current:
            mode = packet['retired'].get(eid, 'deleted')
            conn.execute('UPDATE inbox_messages SET access_mode=%s,source_state=%s WHERE id=%s AND org_id=%s',
                         ('revoked' if mode == 'withdrawn' else 'org', 'current' if mode == 'withdrawn' else mode,
                          source['message_id'], state['org_id']))


def snapshot(conn, state):
    return [dict(r) for r in conn.execute('SELECT id,title,status,owner,due_date FROM tasks WHERE project_id = ANY(%s::uuid[]) ORDER BY id', (list(state['projects'].values()),)).fetchall()]


class QuietClient:
    """Dry run only: the real pipeline runs, but the model proposes nothing, so no API call is made
    and nothing about judgment is measured."""

    def send(self, system, messages, tools):
        from pmo_agents.llm_client import LLMTurnResult, ToolCall
        if any(t.get('name') == 'report_insights' for t in tools):
            return LLMTurnResult('', [ToolCall('q', 'report_insights', {'insights': []})], 'tool_use', [])
        return LLMTurnResult('Nothing to report.', [], 'end_turn', [])


def respond(packet, client=None, connection=None):
    import os
    from pmo_agents.llm_client import ClaudeClient
    from pmo_agents.project_evidence import propose_from_project_evidence
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from pmo_agents import portfolio_reasoning, today_scan
    path = Path(packet['state_path'])
    state = read(path) if path.exists() else None
    if client is None and os.environ.get('CODEX_COMPARISON_DRY_RUN') == '1':
        client = QuietClient()
    meter = Meter(client or ClaudeClient())
    with (connection or connect()) as conn:
        state = state or create_org(conn, packet)
        sync_approved(conn, state, packet)
        sync_evidence(conn, state, packet)
        before = snapshot(conn, state)
        # Establish a generic notice before new evidence is extracted, so corrections may settle it.
        today_scan.run_checks(conn, state['org_id'])
        for project in state['projects'].values():
            propose_from_project_evidence(conn, state['org_id'], project, llm_client=meter, viewer_user_id=state['user_id'])
        today_scan.run_checks(conn, state['org_id'])
        # Portfolio reasoning decides what reaches Today (as the worker runs it every 30 minutes).
        passes = portfolio_reasoning.run_all(conn, state['org_id'], llm_client=meter)
        if passes['errors']:
            raise ComparisonError('portfolio reasoning failed')
        after = snapshot(conn, state)
        if before != after:
            raise ComparisonError('inference altered approved task state')
        queue = AttentionView(conn, state['org_id'], state['user_id']).queue(limit=500)
        if len(queue) >= 500:
            raise ComparisonError('queue may be truncated')
        findings = []
        for item in queue:
            refs = (item.get('proposal') or item).get('evidence_refs') or []
            ids = []
            for ref in refs:
                mid = str(ref.get('inbox_message_id') or ref.get('message_id') or '')
                if mid in state['versions']:
                    # Do not filter retired citations here: the scorer must see actual violations.
                    eid = state['versions'][mid]
                    ids.append(eid if state['sources'][eid]['message_id'] == mid else eid + '@retired')
            findings.append({'id': str(item.get('detail_type', 'item')) + ':' + str(item['id']),
                             'summary': ' '.join(str(item[k]) for k in ('headline', 'why', 'action') if item.get(k)),
                             'evidence_ids': sorted(set(ids)),
                             'state': 'needs_recheck' if item.get('kind') == 'source_recheck' else 'active'})
        out = response(findings, meter, __file__, notes=['Known projects and source routing seeded equally for both sides.', 'Real product extraction, Today checks and portfolio reasoning; no discovery, connector, or writeback comparison.'])
        conn.commit()
    write(path, state)
    return out


if __name__ == '__main__':
    print(json.dumps(respond(json.loads(sys.stdin.read()))))
