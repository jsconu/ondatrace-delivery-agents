"""One-batch reuse must preserve fresh permission checks, not create a persistent cache."""
import pytest

from pmo_agents.portfolio_intelligence import evidence_chain as chain
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory
from tests.test_longitudinal_memory import history, NOW


def test_history_resolves_each_proposal_decision_batch_once_and_rechecks_revocation(
        pg_conn, org_id, member_id, monkeypatch):
    _, source, proposals, decisions = history(pg_conn, org_id)
    items = [("proposal", pid) for pid in proposals] + [("decision", did) for did in decisions]
    calls = []
    original = chain.source_links

    def observed(conn, org, batch):
        calls.append((org, tuple(batch)))
        return original(conn, org, batch)

    monkeypatch.setattr(chain, "source_links", observed)
    readers = memory._readers(pg_conn, org_id, items)
    assert calls == [(org_id, tuple(items))]
    assert all(audience is None for audience in readers.values())
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    readers = memory._readers(pg_conn, org_id, items)
    assert len(calls) == 2
    assert all(audience == frozenset() for audience in readers.values())


@pytest.mark.parametrize("variant", ["shared", "personal", "revoked", "edited", "indirect", "missing"])
def test_complete_memory_matches_duplicate_resolution_control(pg_conn, org_id, member_id, monkeypatch, variant):
    from scripts.memory_resolution_comparison import duplicate_resolution
    _, source, _, decisions = history(pg_conn, org_id, owner=member_id if variant == "personal" else None)
    if variant == "revoked":
        pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    elif variant == "edited":
        pg_conn.execute("UPDATE inbox_messages SET source_state='superseded' WHERE id=%s", (source,))
    elif variant == "missing":
        pg_conn.execute("DELETE FROM inbox_messages WHERE id=%s", (source,))
    elif variant == "indirect":
        pg_conn.execute("UPDATE decision_records SET evidence_refs='[{\"task_source_id\":\"unresolved\"}]'::jsonb "
                        "WHERE id=ANY(%s::uuid[])", (decisions,))
    optimized = memory.build_memory(pg_conn, org_id, member_id, as_of=NOW)
    monkeypatch.setattr(memory, "_readers", duplicate_resolution)
    baseline = memory.build_memory(pg_conn, org_id, member_id, as_of=NOW)
    assert optimized == baseline


def test_diagnostic_rejects_invalid_sizes_before_opening_database(monkeypatch):
    from scripts import memory_resolution_comparison as comparison
    monkeypatch.setattr(comparison.existing, "_connect", lambda: pytest.fail("invalid run connected"))
    for values in ([], [99], [True]):
        with pytest.raises(ValueError):
            comparison.run(sizes=values)
