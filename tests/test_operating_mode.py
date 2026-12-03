from pmo_agents.operating_mode import (
    COACHING_MODE_GUIDANCE,
    apply_coaching_guidance,
    fetch_operating_mode,
    fetch_operating_modes_batch,
    set_operating_mode,
)
from tests.fixtures.portfolio_fixtures import seed_project


def test_fetch_operating_mode_defaults_to_autonomous(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    assert fetch_operating_mode(pg_conn, project_id) == "autonomous"


def test_set_and_fetch_operating_mode_round_trips_to_coaching(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    result = set_operating_mode(pg_conn, project_id, "coaching")

    assert result == {"updated": True}
    assert fetch_operating_mode(pg_conn, project_id) == "coaching"


def test_set_operating_mode_rejects_invalid_value_without_touching_db(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    result = set_operating_mode(pg_conn, project_id, "bogus_mode")

    assert result["updated"] is False
    assert "error" in result
    assert fetch_operating_mode(pg_conn, project_id) == "autonomous"


def test_fetch_operating_modes_batch_returns_correct_value_per_project(pg_conn, org_id):
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    set_operating_mode(pg_conn, project_a, "coaching")

    result = fetch_operating_modes_batch(pg_conn, [project_a, project_b])

    assert result == {project_a: "coaching", project_b: "autonomous"}


def test_fetch_operating_modes_batch_empty_list_returns_empty_dict(pg_conn):
    assert fetch_operating_modes_batch(pg_conn, []) == {}


def test_apply_coaching_guidance_is_noop_for_autonomous():
    prompt = apply_coaching_guidance("You are a risk agent.", "autonomous")

    assert prompt == "You are a risk agent."


def test_apply_coaching_guidance_appends_guidance_for_coaching():
    prompt = apply_coaching_guidance("You are a risk agent.", "coaching")

    assert prompt.startswith("You are a risk agent.")
    assert COACHING_MODE_GUIDANCE in prompt
