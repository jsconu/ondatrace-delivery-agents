from pmo_agents.docs_export.sections import (
    build_digest_doc_sections,
    build_portfolio_doc_sections,
    build_project_status_doc_sections,
    build_retrospective_doc_sections,
)

_BUCKETS = ["on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data"]


def _empty_health() -> dict:
    return {bucket: {"count": 0, "pct": 0.0} for bucket in _BUCKETS} | {"total_projects": 0}


def test_build_portfolio_doc_sections_handles_no_report():
    sections = build_portfolio_doc_sections(None, _BUCKETS)
    assert len(sections) == 1
    assert "No portfolio rollup" in sections[0].paragraphs[0]


def test_build_portfolio_doc_sections_renders_health_and_attention_and_risks():
    report = {
        "trend": "flat",
        "portfolio_health": _empty_health() | {"on_track": {"count": 3, "pct": 1.0}, "total_projects": 3},
        "attention_needed": [
            {"project_id": "p1", "project_name": "Website Redesign", "score": 30, "reasons": ["off_track (weight 30)"]},
        ],
        "top_risks": [
            {"group_key": "g1", "severity": "high", "theme": "Vendor delays", "project_count": 2},
        ],
        "budget_rollup": {"available": False, "reason": "no budget data"},
    }
    sections = build_portfolio_doc_sections(report, _BUCKETS)
    health_section = next(s for s in sections if s.heading == "Health")
    assert "on_track: 3 (100%)" in health_section.bullets

    attention_section = next(s for s in sections if s.heading == "Attention needed")
    assert "Website Redesign (score 30): off_track (weight 30)" in attention_section.bullets

    risks_section = next(s for s in sections if s.heading == "Top risks across the portfolio")
    assert "[high] Vendor delays (2 project(s))" in risks_section.bullets

    budget_section = next(s for s in sections if s.heading == "Budget")
    assert "no budget data" in budget_section.paragraphs[0]


def test_build_portfolio_doc_sections_empty_attention_and_risks_get_readable_placeholder():
    report = {
        "trend": "baseline", "portfolio_health": _empty_health(),
        "attention_needed": [], "top_risks": [], "budget_rollup": {"available": False},
    }
    sections = build_portfolio_doc_sections(report, _BUCKETS)
    attention_section = next(s for s in sections if s.heading == "Attention needed")
    assert attention_section.paragraphs == ["No projects currently need attention."]


def test_build_project_status_doc_sections_handles_no_status():
    sections = build_project_status_doc_sections("Website Redesign", None, [], [])
    status_section = next(s for s in sections if s.heading == "Status")
    assert "No status report" in status_section.paragraphs[0]
    open_risks_section = next(s for s in sections if s.heading == "Open risks")
    assert open_risks_section.paragraphs == ["No open risks for this project."]


def test_build_project_status_doc_sections_renders_narrative_citations_blockers_milestones():
    status = {
        "overall_status": "at_risk", "confidence": "normal", "created_at": "2026-09-08",
        "narrative_summary": "Vendor delay is the main risk.",
        "status_citations": ["Vendor asset delivery is overdue"],
        "blockers": [{"item_type": "task", "title": "Integrate assets", "owner": None, "age_days": 5}],
        "milestone_status": [{"name": "Launch", "status": "at_risk"}],
    }
    open_risks = [
        {"severity": "high", "risk_description": "Vendor delay", "category": "schedule",
         "first_detected_date": "2026-09-01", "suggested_action": "Escalate to vendor"},
    ]
    sections = build_project_status_doc_sections("Website Redesign", status, open_risks, [])

    narrative_section = next(s for s in sections if s.heading == "Narrative")
    assert narrative_section.paragraphs == ["Vendor delay is the main risk."]

    citations_section = next(s for s in sections if s.heading == "Citations")
    assert citations_section.bullets == ["Vendor asset delivery is overdue"]

    blockers_section = next(s for s in sections if s.heading == "Blockers")
    assert "unassigned" in blockers_section.bullets[0]
    assert "blocked 5 day(s)" in blockers_section.bullets[0]

    milestones_section = next(s for s in sections if s.heading == "Milestones")
    assert milestones_section.bullets == ["Launch: at_risk"]

    risks_section = next(s for s in sections if s.heading == "Open risks")
    assert "Escalate to vendor" in risks_section.bullets[0]
    assert "[high] Vendor delay" in risks_section.bullets[0]


def test_build_retrospective_doc_sections():
    retrospective = {"overview": "The project shipped on time.", "lessons_learned": ["Buffer vendor schedules."]}
    sections = build_retrospective_doc_sections(retrospective)
    overview_section = next(s for s in sections if s.heading == "Overview")
    assert overview_section.paragraphs == ["The project shipped on time."]
    lessons_section = next(s for s in sections if s.heading == "Lessons learned")
    assert lessons_section.bullets == ["Buffer vendor schedules."]


def test_build_retrospective_doc_sections_no_lessons_omits_that_section():
    sections = build_retrospective_doc_sections({"overview": "Nothing much to say.", "lessons_learned": []})
    assert not any(s.heading == "Lessons learned" for s in sections)


def test_build_digest_doc_sections_splits_body_into_paragraphs():
    notification = {"title": "Weekly digest", "body": "Website Redesign: on_track, 0 new risk(s).\nMobile App: at_risk, 1 new risk(s)."}
    sections = build_digest_doc_sections(notification)
    assert len(sections) == 1
    assert sections[0].paragraphs == [
        "Website Redesign: on_track, 0 new risk(s).",
        "Mobile App: at_risk, 1 new risk(s).",
    ]
