"""Two requests creating a Lite org's project at the same moment must not both succeed."""
import threading

import psycopg
from psycopg.rows import dict_row

from pmo_agents.billing.lite_policy import LiteCapability
from pmo_agents.billing.lite_store import check_lite_write, create_lite_plan
from pmo_agents.config import settings
from tests.fixtures.portfolio_fixtures import seed_project


def test_concurrent_project_creation_respects_the_one_project_cap():
    url = settings.test_database_url
    with psycopg.connect(url, row_factory=dict_row, autocommit=True) as setup:
        org = str(setup.execute(
            "INSERT INTO orgs (name, billing_exempt) VALUES ('Lite race', false) RETURNING id").fetchone()["id"])
    try:
        with psycopg.connect(url, row_factory=dict_row) as c:
            assert create_lite_plan(c, org)
            c.commit()
        barrier, results = threading.Barrier(4), []

        def attempt(n):
            with psycopg.connect(url, row_factory=dict_row) as conn:
                barrier.wait()
                decision = check_lite_write(conn, org, LiteCapability.CREATE_PROJECT)   # locks the org row
                if decision is not None and decision.allowed:
                    seed_project(conn, org, f"Race {n}")
                conn.commit()
                results.append(decision is not None and decision.allowed)

        threads = [threading.Thread(target=attempt, args=(n,)) for n in range(4)]
        [t.start() for t in threads]
        [t.join(timeout=60) for t in threads]
        assert len(results) == 4 and sum(results) == 1
        with psycopg.connect(url, row_factory=dict_row) as c:
            assert c.execute("SELECT count(*) AS n FROM projects WHERE org_id=%s", (org,)).fetchone()["n"] == 1
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DELETE FROM orgs WHERE id=%s", (org,))
