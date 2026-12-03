from pmo_agents.sensei.content import PAGE_CONTENT, content_for
from pmo_agents.sensei.routing import page_key_for_path
from pmo_agents.sensei.tiers import tier_for_points_level


def test_tier_for_points_level_maps_correctly():
    assert tier_for_points_level(1) == "novice"
    assert tier_for_points_level(2) == "practitioner"
    assert tier_for_points_level(3) == "practitioner"
    assert tier_for_points_level(4) == "expert"
    assert tier_for_points_level(5) == "expert"


def test_page_key_for_path_matches_known_pages():
    assert page_key_for_path("/orgs/abc/getting-started") == "getting_started"
    assert page_key_for_path("/orgs/abc/today") == "getting_started"
    assert page_key_for_path("/orgs/abc/projects/xyz/task-updates") == "task_updates"
    assert page_key_for_path("/orgs/abc/projects/xyz/backlog") == "backlog"
    assert page_key_for_path("/orgs/abc/projects/xyz/resources") == "resources"
    assert page_key_for_path("/orgs/abc/projects/xyz/schedule") == "schedule"
    assert page_key_for_path("/orgs/abc/ranking") == "ranking"
    assert page_key_for_path("/orgs/abc/portfolio") == "portfolio"
    assert page_key_for_path("/orgs/abc/portfolio/health") == "portfolio"
    assert page_key_for_path("/orgs/abc/projects/xyz") == "project_detail"


def test_page_key_for_path_falls_back_to_general_for_an_unrecognized_page():
    assert page_key_for_path("/orgs/abc/drafts") == "general"
    assert page_key_for_path("/help") == "general"


def test_content_for_falls_back_to_general_for_an_unknown_page_key():
    assert content_for("not_a_real_page") is PAGE_CONTENT["general"]


def test_every_page_has_all_three_tiers_and_at_least_one_well_formed_scenario():
    for entry in PAGE_CONTENT.values():
        assert set(entry["tips"].keys()) == {"novice", "practitioner", "expert"}
        assert all(entry["tips"][tier].strip() for tier in entry["tips"])
        assert entry["extended"]["intro"].strip()
        scenarios = entry["extended"]["scenarios"]
        assert len(scenarios) >= 1
        for scenario in scenarios:
            assert 0 <= scenario["correct_index"] < len(scenario["choices"])
            assert scenario["explanation"].strip()
