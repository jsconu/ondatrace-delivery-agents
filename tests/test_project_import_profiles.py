from pmo_agents.project_import.profiles import KNOWN_PROFILES, detect_profile


def test_detect_profile_matches_jira():
    headers = ["Issue key", "Issue Type", "Summary", "Assignee", "Status", "Due date"]
    assert detect_profile(headers) == "jira"


def test_detect_profile_matches_azure_devops():
    headers = ["ID", "Work Item Type", "Title", "State", "Assigned To", "Target Date"]
    assert detect_profile(headers) == "azure_devops"


def test_detect_profile_matches_ms_project():
    headers = ["Task Name", "Duration", "Predecessors", "Start", "Finish"]
    assert detect_profile(headers) == "ms_project"


def test_detect_profile_missing_one_signature_header_returns_none():
    # Missing "Issue Type" -- not a full signature match, even though it looks close.
    headers = ["Issue key", "Summary", "Assignee"]
    assert detect_profile(headers) is None


def test_detect_profile_returns_none_for_unrelated_headers():
    # Custom Monday/Smartsheet-shaped board -- always goes through the plain manual mapper.
    headers = ["Item", "Person", "Status", "Timeline"]
    assert detect_profile(headers) is None


def test_every_known_profile_declares_a_display_name():
    for name, profile in KNOWN_PROFILES.items():
        assert profile["display_name"], name
