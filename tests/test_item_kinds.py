"""item_kinds: each kind of Today item is either open or reviewed, never both and never neither."""

import itertools

import pytest

from pmo_agents.portfolio_intelligence import item_kinds
from tests.fixtures.portfolio_fixtures import seed_project

DECISION_STATUSES = ("proposed", "active", "superseded", "withdrawn")
OUTCOMES = ("not_tracked", "pending", "improving", "achieved", "mixed", "failed")


def test_every_decision_is_open_or_reviewed_exactly_once(pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Atlas")
    for status, outcome in itertools.product(DECISION_STATUSES, OUTCOMES):
        pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, status, outcome_status) "
                        "VALUES (%s, %s, %s, %s, %s)", (org_id, pid, f"{status}/{outcome}", status, outcome))
    count = lambda where: pg_conn.execute(
        f"SELECT count(*) AS n FROM decision_records WHERE org_id = %s AND {where}", (org_id,)).fetchone()["n"]
    total = len(DECISION_STATUSES) * len(OUTCOMES)
    assert count(item_kinds.open_where("decision")) + count(item_kinds.reviewed_where("decision")) == total
    # An active decision whose outcome isn't tracked is a recorded decision: reviewed, not open.
    assert count("status = 'active' AND outcome_status = 'not_tracked' AND "
                 + item_kinds.reviewed_where("decision")) == 1


@pytest.mark.parametrize("kind", item_kinds.ITEM_TYPES)
def test_reviewed_is_the_complement_of_open(kind):
    assert item_kinds.reviewed_where(kind, "x") == f"NOT {item_kinds.open_where(kind, 'x')}"


def test_headlines_name_items_and_open_only_leaves_out_handled_ones(pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, "Atlas")
    ids = {}
    for status in ("proposed", "withdrawn"):
        ids[status] = str(pg_conn.execute(
            "INSERT INTO decision_records (org_id, project_id, decision_text, status) VALUES (%s, %s, %s, %s) "
            "RETURNING id", (org_id, pid, f"Decision {status}", status)).fetchone()["id"])
    keys = [("decision", i) for i in ids.values()]
    assert set(item_kinds.headlines(pg_conn, org_id, keys).values()) == {"Decision proposed", "Decision withdrawn"}
    assert list(item_kinds.headlines(pg_conn, org_id, keys, open_only=True).values()) == ["Decision proposed"]
