"""paging_checkpoint: sealed sync progress that only reads back for the scope it was made for."""
from datetime import datetime, timezone

import pytest

from pmo_agents import paging_checkpoint as pc


def test_progress_reads_back_only_for_its_own_scope():
    mine = pc.scope("org-1", "conn-1", "user-1", " Pat@Example.com")
    started = datetime(2026, 10, 12, 9, tzinfo=timezone.utc)
    sealed = pc.seal(mine, started, provider={"next": "p2"})
    progress = pc.read(sealed, pc.scope("org-1", "conn-1", "user-1", "pat@example.com"))
    assert progress["started_at"] == started and progress["provider"] == {"next": "p2"}
    with pytest.raises(pc.CheckpointMismatch):
        pc.read(sealed, pc.scope("org-2", "conn-1", "user-1", "pat@example.com"))
    with pytest.raises(pc.CheckpointMismatch):
        pc.read(sealed, pc.scope("org-1", "conn-1", "user-1", "someone@else.com"))
    assert pc.read(None, mine) is None


def test_an_older_naive_start_time_reads_as_utc():
    mine = pc.scope("o", "c", "u", "a")
    progress = pc.read(pc.seal(mine, datetime(2026, 10, 12, 9)), mine)
    assert progress["started_at"].tzinfo is not None
