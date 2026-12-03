"""Native PostgreSQL snapshot races. PGlite's single-session executor cannot prove these."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os
import threading
import uuid

import psycopg
from psycopg.rows import dict_row
import pytest

from pmo_agents import agent_config, portfolio_reasoning as pr
from pmo_agents.config import settings
from tests.test_portfolio_reasoning import Model

pytestmark = pytest.mark.skipif(os.environ.get('ONDATRACE_TEST_SKIP_NATIVE_CONCURRENCY') == '1',
                               reason='Native independent-session PostgreSQL test; explicitly disabled for PGlite diagnostics.')


@contextmanager
def sessions():
    admin = psycopg.connect(settings.test_database_url, row_factory=dict_row, autocommit=True)
    reader = psycopg.connect(settings.test_database_url, row_factory=dict_row)
    org = None
    try:
        admin.execute("SET statement_timeout='3s'")
        reader.execute("SET statement_timeout='3s'")
        org = str(admin.execute('INSERT INTO orgs(name) VALUES (%s) RETURNING id',
                                ('[revision-race] '+uuid.uuid4().hex,)).fetchone()['id'])
        pid = admin.execute("INSERT INTO projects(org_id,project_name,status) VALUES (%s,'Solo','finalized') RETURNING id", (org,)).fetchone()['id']
        mid = str(admin.execute("INSERT INTO inbox_messages(org_id,source,author,body) VALUES (%s,'email','Dana','Original assignment.') RETURNING id", (org,)).fetchone()['id'])
        admin.execute('INSERT INTO project_evidence_links(project_id,inbox_message_id) VALUES (%s,%s)', (pid,mid))
        yield admin, reader, org, mid
    finally:
        reader.rollback(); reader.close()
        if admin.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            admin.execute('ROLLBACK')
        if org: admin.execute('DELETE FROM orgs WHERE id=%s', (org,))
        admin.close()


def test_native_source_edit_can_commit_during_inference_and_prevents_reuse():
    with sessions() as (writer, reader, org, mid):
        def inference(turn):
            # This must finish while inference is running: there is no epoch lock
            # held across the model request.
            writer.execute("UPDATE inbox_messages SET body='Corrected assignment.' WHERE id=%s", (mid,))
            return []
        pr.run_pass(reader,org,llm_client=Model(inference),now=datetime.now(timezone.utc))
        assert agent_config.get_config(reader,pr.AGENT,'state:org',org)['reuse'] is None
        reader.commit()
        model = Model(lambda t: [])
        pr.run_pass(reader,org,llm_client=model,now=datetime.now(timezone.utc))
        assert any(e['text']=='Corrected assignment.' for e in model.turns[0]['evidence'])


def test_native_uncommitted_edit_invalidates_reuse_after_commit():
    with sessions() as (writer, reader, org, mid):
        writer.execute('BEGIN')
        writer.execute("UPDATE inbox_messages SET body='Committed while reasoning.' WHERE id=%s", (mid,))
        entered, continue_inference = threading.Event(), threading.Event()
        outcomes = []
        def inference(turn):
            entered.set()
            assert continue_inference.wait(2)
            return []
        def run():
            try:
                pr.run_pass(reader,org,llm_client=Model(inference),now=datetime.now(timezone.utc))
                outcomes.append(agent_config.get_config(reader,pr.AGENT,'state:org',org))
            except Exception as exc:
                outcomes.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        try:
            assert entered.wait(2)
            continue_inference.set()
            writer.execute('COMMIT')
            thread.join(5)
            assert not thread.is_alive()
            assert len(outcomes)==1 and isinstance(outcomes[0],dict), outcomes
            from pmo_agents import reasoning_revisions
            cache = outcomes[0]['reuse'] or {}
            assert not reasoning_revisions.reusable(outcomes[0], reasoning_revisions.read(reader,org),
                                                     datetime.now(timezone.utc), cache.get('policy',''))
        finally:
            continue_inference.set()
            thread.join(5)


def test_native_source_updates_commit_while_fact_cleanup_waits_for_inference():
    from pmo_agents import source_facts
    with sessions() as (writer,reader,org,mid):
        pid = writer.execute('SELECT id FROM projects WHERE org_id=%s', (org,)).fetchone()['id']
        source_facts.record(reader,org_id=org,project_id=pid,message_id=mid,kind='assignment',quote='Original assignment.')
        reader.commit()
        writer.execute("UPDATE inbox_messages SET body='Updated before reasoning.' WHERE id=%s", (mid,))
        def inference(turn):
            # _facts retired obsolete support before this call. Its counter write
            # must not impose an organization-wide barrier on this other session.
            writer.execute("UPDATE inbox_messages SET body='Updated during reasoning.' WHERE id=%s", (mid,))
            return []
        pr.run_pass(reader,org,llm_client=Model(inference),now=datetime.now(timezone.utc))
        assert agent_config.get_config(reader,pr.AGENT,'state:org',org)['reuse'] is None
