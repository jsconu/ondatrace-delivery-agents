import json
from datetime import datetime,timezone
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory
from pmo_agents.config import settings
from tests.test_longitudinal_memory import history
from tests.test_portfolio_reasoning import _owner


def test_incremental_lookup_matches_original_read_and_tracks_edits(pg_conn,org_id,monkeypatch):
    owner=_owner(pg_conn,org_id)
    _,_,proposals,decisions=history(pg_conn,org_id)
    clock=datetime.now(timezone.utc)
    monkeypatch.setattr(settings,'memory_indexed_link_lookup',True)
    new=memory.build_memory(pg_conn,org_id,owner,as_of=clock)
    monkeypatch.setattr(settings,'memory_indexed_link_lookup',False)
    assert new==memory.build_memory(pg_conn,org_id,owner,as_of=clock)
    pg_conn.execute('UPDATE decision_records SET linked_change_proposal_ids=%s::jsonb WHERE id=%s',(json.dumps([proposals[0],proposals[0]]),decisions[-1]))
    keys=pg_conn.execute('SELECT proposal_key FROM decision_proposal_links WHERE decision_id=%s',(decisions[-1],)).fetchall()
    assert [k['proposal_key'] for k in keys]==[proposals[0]]
    old=memory.build_memory(pg_conn,org_id,owner,as_of=clock)
    monkeypatch.setattr(settings,'memory_indexed_link_lookup',True)
    assert old==memory.build_memory(pg_conn,org_id,owner,as_of=clock)
    pg_conn.execute('DELETE FROM decision_records WHERE id=%s',(decisions[-1],))
    assert not pg_conn.execute('SELECT 1 FROM decision_proposal_links WHERE decision_id=%s',(decisions[-1],)).fetchone()
