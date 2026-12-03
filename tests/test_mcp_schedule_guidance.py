"""The card's date form suggests a date and names who to check with, only from what the finding already shows."""
from unittest.mock import MagicMock

from pmo_agents import mcp_schedule

PORTAL, PLATFORM = "85701e57-18ae-4ce0-876e-cbf00faf0d85", "cf005440-b634-44d4-9615-a03d1c3759bc"


def _conn(*rows):
    """A connection whose successive execute(...).fetchone()/fetchall() calls return the given values."""
    conn = MagicMock()
    results = []
    for value in rows:
        result = MagicMock()
        result.fetchone.return_value = value
        result.fetchall.return_value = value
        results.append(result)
    conn.execute.side_effect = results
    return conn


def _forecasts():
    return [{"project_id": PLATFORM, "name": "Platform API", "target_completion_date": "2026-12-07"},
            {"project_id": PORTAL, "name": "Portal 2.0", "target_completion_date": "2026-12-21"}]


def test_a_waiting_proposal_is_the_suggestion():
    detail = {"diffusion": {"target_project_id": PORTAL, "observed_value": "2026-11-25", "expected_value": "2026-12-03"}}
    platform, portal = mcp_schedule.suggest_dates(_conn(None, {"proposed_value": "2027-01-04"}), "org", detail, _forecasts())
    assert "suggested_date" not in platform   # no basis for Platform API, so nothing is suggested
    assert portal["suggested_date"] == "2027-01-04"
    assert portal["suggested_reason"] == "A proposed change to this date is already waiting on Today."


def test_otherwise_the_target_moves_as_far_as_the_work_it_waits_on():
    detail = {"diffusion": {"target_project_id": PORTAL, "observed_value": "2026-11-25", "expected_value": "2026-12-03"}}
    _, portal = mcp_schedule.suggest_dates(_conn(None, None), "org", detail, _forecasts())
    assert portal["suggested_date"] == "2026-12-29"
    assert portal["suggested_reason"] == ("The work this project waits on moved 8 days later, from November 25, 2026 to "
                                          "December 3, 2026. This moves the target date by the same amount.")


def test_no_suggestion_without_a_basis():
    for diffusion in ({}, {"target_project_id": PORTAL, "observed_value": "2026-12-03", "expected_value": "2026-11-25"},
                      {"target_project_id": PORTAL, "observed_value": "soon", "expected_value": "2026-12-03"}):
        forecasts = mcp_schedule.suggest_dates(_conn(None, None), "org", {"diffusion": diffusion}, _forecasts())
        assert all("suggested_date" not in forecast for forecast in forecasts)
    # A waiting proposal for the date the project already has is not a suggestion either.
    same = mcp_schedule.suggest_dates(_conn(None, {"proposed_value": "2026-12-21"}), "org", {}, _forecasts())
    assert "suggested_date" not in same[1]


def test_who_to_check_with_is_limited_to_names_already_on_the_finding(monkeypatch):
    monkeypatch.setattr(mcp_schedule.shared, "recipients", lambda *args: [{"id": "reader", "email": "morgan@example.com"}])
    detail = {
        "diffusion": {"decision_id": "decision"},
        "projects": [{"id": PLATFORM, "name": "Platform API"}],
        "evidence": [
            {"author": "Platform sprint 23 review", "is_meeting": True, "source_label": "Meeting transcript"},
            {"author": "Priya Shah", "is_meeting": False, "source_label": "Slack"},
            {"author": "Hidden Person", "is_meeting": False, "restricted": True, "source_label": "Email"},
            {"author": "kevin  doyle", "is_meeting": False, "source_label": "Email"},   # same person as the approver
            {"author": None, "is_meeting": False, "source_label": "Jira"},
        ],
    }
    managers = [{"id": "me", "email": "me@example.com"}, {"id": "reader", "email": "morgan@example.com"},
                {"id": "outsider", "email": "cannot-read@example.com"}]
    people = mcp_schedule.align_with(_conn({"actor": "Kevin Doyle"}, managers), "org", "me", "finding", detail)
    assert people == [
        {"name": "Kevin Doyle", "why": "Approved the change this finding follows"},
        {"name": "morgan@example.com", "why": "Manages Platform API"},
        {"name": "Priya Shah", "why": "In the evidence: Slack"},
    ]


def test_the_recommended_action_is_the_suggested_date_then_asking_then_nothing():
    forecasts = _forecasts()
    forecasts[0]["suggested_date"] = "2026-12-15"
    forecasts[1]["suggested_date"] = "2027-01-04"
    detail = {"diffusion": {"target_project_id": PORTAL}}
    asking = {"recipients": []}
    # A suggested date wins, for the project the finding is about when it is one of them.
    assert mcp_schedule.recommended_action(detail, {"owned_forecasts": forecasts, "date_check": asking}) == {
        "kind": "forecast", "project_id": PORTAL,
        "why": "Ondatrace has a date to suggest for Portal 2.0. The date is yours to change."}
    # With people to check with, it says to reach out to them first, and still leaves the date to the manager.
    people = [{"name": name, "why": "x"} for name in ("Kevin Doyle", "Priya Shah", "Tom Reilly", "A Fourth")]
    for count, ending in ((1, "reach out to Kevin Doyle first."), (2, "reach out to Kevin Doyle and Priya Shah first."),
                          (4, "reach out to Kevin Doyle, Priya Shah and Tom Reilly first.")):
        why = mcp_schedule.recommended_action(detail, {"owned_forecasts": forecasts, "align_with": people[:count]})["why"]
        assert why == ("Ondatrace has a date to suggest for Portal 2.0. The date is yours to change. "
                       "Others depend on it, so " + ending)
    assert mcp_schedule.recommended_action({}, {"owned_forecasts": forecasts})["project_id"] == PLATFORM
    # No suggestion, a date still to confirm and nobody asked yet: ask first.
    assert mcp_schedule.recommended_action(detail, {"owned_forecasts": _forecasts(), "date_check": asking}) == {
        "kind": "ask_date", "why": "The date needs confirming before anything changes."}
    # Someone has already been asked, or there is nothing to act on: leave the usual order.
    assert mcp_schedule.recommended_action(detail, {"owned_forecasts": [], "date_check": {"state": "open", "owner": "x"}}) is None
    assert mcp_schedule.recommended_action(detail, {"owned_forecasts": _forecasts()}) is None
