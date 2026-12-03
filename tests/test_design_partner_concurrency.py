"""Separate PostgreSQL sessions competing for the last design-partner place."""
import threading
import time

import psycopg
from psycopg.rows import dict_row

from pmo_agents.billing import design_partner
from pmo_agents.billing.lite_store import create_lite_plan
from pmo_agents.config import settings


def test_two_accounts_cannot_take_the_last_place(monkeypatch):
    with psycopg.connect(settings.test_database_url, row_factory=dict_row, autocommit=True) as admin:
        orgs = [str(admin.execute(
            "INSERT INTO orgs(name,is_pilot,billing_exempt) VALUES ('Partner concurrency',false,false) RETURNING id"
        ).fetchone()["id"]) for _ in range(2)]
        try:
            with psycopg.connect(settings.test_database_url, row_factory=dict_row) as setup:
                for org in orgs:
                    assert create_lite_plan(setup, org)
            monkeypatch.setattr(design_partner, "PLACES", design_partner.places_taken(admin) + 1)
            with psycopg.connect(settings.test_database_url, row_factory=dict_row) as first:
                with psycopg.connect(settings.test_database_url, row_factory=dict_row) as second:
                    second.execute("SET statement_timeout='5s'")
                    design_partner.start(first, orgs[0])
                    outcome = []
                    finished = threading.Event()

                    def compete():
                        try:
                            design_partner.start(second, orgs[1])
                            second.commit()
                            outcome.append("started")
                        except design_partner.NotEligible:
                            second.rollback()
                            outcome.append("full")
                        finally:
                            finished.set()

                    thread = threading.Thread(target=compete)
                    thread.start()
                    try:
                        deadline = time.monotonic() + 3
                        blocked = False
                        while not finished.is_set() and time.monotonic() < deadline:
                            blocked = admin.execute("SELECT %s = ANY(pg_blocking_pids(%s)) AS blocked",
                                                    (first.info.backend_pid, second.info.backend_pid)).fetchone()["blocked"]
                            if blocked:
                                break
                            time.sleep(0.01)
                        assert blocked, "The second activation must wait while the last place is uncommitted."
                    finally:
                        first.commit()
                        thread.join(6)
                    assert not thread.is_alive() and outcome == ["full"]
            assert admin.execute(
                "SELECT count(*) AS n FROM orgs WHERE id=ANY(%s::uuid[]) AND design_partner_started_at IS NOT NULL",
                (orgs,)).fetchone()["n"] == 1
        finally:
            admin.execute("DELETE FROM orgs WHERE id=ANY(%s::uuid[])", (orgs,))
