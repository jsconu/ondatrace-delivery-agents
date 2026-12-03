from pmo_agents.portfolio_agent.risk_clustering import cluster_portfolio_risks

PROJECT_NAMES = {"p1": "Alpha", "p2": "Beta", "p3": "Gamma"}


def _risk(project_id, risk_key, description, severity="high", category="dependency"):
    return {
        "project_id": project_id, "risk_key": risk_key, "risk_description": description,
        "severity": severity, "category": category,
    }


def test_three_similar_risks_across_projects_cluster_into_one_group():
    batch = {
        "p1": [_risk("p1", "r1", "Vendor integration is 3 weeks behind and blocks the launch milestone")],
        "p2": [_risk("p2", "r1", "Vendor integration is behind schedule and blocking the launch milestone")],
        "p3": [_risk("p3", "r1", "Vendor integration behind schedule, blocking launch milestone")],
    }
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert len(groups) == 1
    assert groups[0]["project_count"] == 3


def test_dissimilar_risks_stay_separate():
    batch = {
        "p1": [_risk("p1", "r1", "Vendor integration is 3 weeks behind and blocks the launch milestone")],
        "p2": [_risk("p2", "r1", "Database migration script has a bug in the retry logic")],
    }
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert len(groups) == 2
    assert all(g["project_count"] == 1 for g in groups)


def test_theme_fallback_never_blank():
    batch = {"p1": [_risk("p1", "r1", "Some risk description")]}
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert groups[0]["theme"]
    assert len(groups[0]["theme"]) > 0


def test_group_key_is_deterministic_sorted_member_ids():
    batch = {
        "p2": [_risk("p2", "rB", "Same underlying risk description here")],
        "p1": [_risk("p1", "rA", "Same underlying risk description here")],
    }
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert len(groups) == 1
    assert groups[0]["group_key"] == "riskgroup:p1:rA:p2:rB"


def test_group_severity_is_max_among_members():
    batch = {
        "p1": [_risk("p1", "r1", "Shared risk description text here", severity="low")],
        "p2": [_risk("p2", "r1", "Shared risk description text here", severity="high")],
    }
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert groups[0]["severity"] == "high"


def test_sorted_by_group_score_severity_and_project_count_desc():
    batch = {
        "p1": [_risk("p1", "low1", "Totally unrelated low risk topic alpha", severity="low")],
        "p2": [_risk("p2", "high1", "Totally unrelated high risk topic beta", severity="high")],
    }
    groups = cluster_portfolio_risks(batch, PROJECT_NAMES)
    assert groups[0]["severity"] == "high"


def test_max_top_risks_groups_truncation():
    # Genuinely distinct topics (not a shared template with one number varying, which would
    # cluster together via high sequence/token overlap) so each becomes its own group.
    topics = [
        "vendor contract renewal delayed past deadline",
        "database schema migration causing downtime",
        "customer support ticket backlog growing",
        "mobile app crash rate increased after release",
        "payment gateway timeout errors reported",
        "security audit found outdated dependencies",
        "hiring freeze affecting engineering headcount",
        "cloud infrastructure costs exceeding budget",
        "third party api rate limits being hit",
        "data warehouse query performance degraded",
        "onboarding flow abandonment rate rising",
        "internationalization effort behind schedule",
        "accessibility compliance gaps identified",
        "load testing revealed scaling bottleneck",
        "documentation outdated for new features",
    ]
    batch = {f"p{i}": [_risk(f"p{i}", "r1", topic)] for i, topic in enumerate(topics)}
    groups = cluster_portfolio_risks(batch, {}, config={"max_top_risks_groups": 5})
    assert len(groups) == 5
