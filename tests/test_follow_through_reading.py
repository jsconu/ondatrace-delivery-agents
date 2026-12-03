"""Every follow-through wording, from plain values: no database needed."""
import re
from datetime import date, datetime, timezone

import pytest

from pmo_agents.portfolio_intelligence import follow_through_reading as r


def fact(kind, observation, **kw):
    return r.Fact(kind=kind, observation=observation, label=kw.pop("label", "DM-88"), field=kw.pop("field", "due_date"),
                  expected=kw.pop("expected", "2026-11-21"), **kw)


def test_a_stale_reading_draws_no_conclusion_whatever_it_showed():
    for observation in ("matches", "divergent", "unknown"):
        said = r.read(fact(r.SOURCE, observation, observed="2026-11-14", source_name="Jira", stale=True,
                           last_read=datetime(2026, 11, 2, tzinfo=timezone.utc)))
        assert said.headline == "Can't check DM-88: Jira is out of date"
        assert "has not been read since then, so the current date is unknown" in said.reason
        assert "check the current date in Jira before updating the plan" in said.next_step


def test_a_customer_commitment_gap_is_not_called_a_mismatch():
    said = r.read(fact(r.CUSTOMER_COMMITMENT, "divergent", label="Portal 2.0", expected="2026-12-01", observed="2026-11-23"))
    assert said.headline == "Customer promise at risk: Portal 2.0"
    assert "after Portal 2.0's customer commitment of November 23" in said.reason
    assert "mismatch" not in said.headline.lower() and "Agree with the owners" in said.next_step


def test_a_dependent_task_gap_names_the_task():
    said = r.read(fact(r.DEPENDENT_TASK, "divergent", label="Launch", expected="2026-10-20", observed="2026-10-18",
                       dependent_task="Go live"))
    assert said.headline == "Dependent task now due first: Launch" and "dependent task Go live" in said.reason


def test_a_connected_plan_says_the_connection_alone_proves_nothing():
    said = r.read(fact(r.CONNECTED_PLAN, "needs_review", label="Training", origin="API", path=("API", "Launch", "Training")))
    assert "API → Launch → Training" in said.reason and "does not prove" in said.reason


@pytest.mark.parametrize("observation,headline", [("matches", "The date already matches"), ("divergent", "Which date should the team use")])
def test_a_source_backed_project_date(observation, headline):
    said = r.read(fact(r.CLAIM, observation, label="the Launch date in an email", observed="2026-11-14", source_name="an email"))
    assert said.headline.startswith(headline)
    assert ("An email still says" in said.reason) == (observation == "divergent")


@pytest.mark.parametrize("kind,observation", [
    (r.SOURCE, "matches"), (r.SOURCE, "divergent"), (r.SOURCE, "unknown"), (r.CLAIM, "matches"), (r.CLAIM, "divergent"),
    (r.CONNECTED_PLAN, "needs_review"), (r.CUSTOMER_COMMITMENT, "divergent"), (r.DEPENDENT_TASK, "divergent")])
def test_no_wording_shows_a_stored_date(kind, observation):
    said = r.read(fact(kind, observation, observed="2026-11-14", source_name="Jira"))
    for text in (said.headline, said.reason, said.next_step):
        assert not re.search(r"\d{4}-\d{2}-\d{2}", text) and "due_date" not in text


def test_plain_values():
    assert r.plain("2026-10-20", today=date(2026, 1, 1)) == "October 20"
    assert r.plain("2027-01-05", today=date(2026, 1, 1)) == "January 5, 2027"
    assert r.plain(None) == "nothing" and r.plain("in_progress") == "in progress"
