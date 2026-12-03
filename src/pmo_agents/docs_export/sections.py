"""Pure functions, no DB/HTTP -- turn already-fetched data (the exact same data the corresponding
PDF/HTML route already has in hand: see webapp/routes/portfolio.py::portfolio_export_pdf,
webapp/routes/projects.py::project_export_pdf, portfolio_pdf.html, project_status_pdf.html) into
a provider-agnostic list[DocSection]. Neither client module (google_docs_client.py/word_client.py)
nor any webapp route builds DocSection content directly -- this module is the single place that
decision lives, so both providers' exports always describe the exact same content.
"""

from __future__ import annotations

from pmo_agents.docs_export.base import DocSection


def build_portfolio_doc_sections(report: dict | None, buckets: list[str]) -> list[DocSection]:
    if report is None:
        return [DocSection(paragraphs=["No portfolio rollup has been run for this org yet."])]

    health = report.get("portfolio_health") or {}
    health_bullets = [
        f"{bucket}: {(health.get(bucket) or {}).get('count', 0)} "
        f"({(health.get(bucket) or {}).get('pct', 0) * 100:.0f}%)"
        for bucket in buckets
    ]
    sections = [
        DocSection(
            heading="Health",
            paragraphs=[f"Total projects: {health.get('total_projects', 0)}", f"Trend: {report.get('trend')}"],
            bullets=health_bullets,
        ),
    ]

    attention_needed = report.get("attention_needed") or []
    if attention_needed:
        bullets = [
            f"{item['project_name']} (score {item['score']}): "
            f"{item.get('reason_summary') or '; '.join(item.get('reasons') or [])}"
            for item in attention_needed
        ]
        sections.append(DocSection(heading="Attention needed", bullets=bullets))
    else:
        sections.append(DocSection(heading="Attention needed", paragraphs=["No projects currently need attention."]))

    top_risks = report.get("top_risks") or []
    if top_risks:
        bullets = [
            f"[{group['severity']}] {group['theme']} ({group.get('project_count', 0)} project(s))"
            for group in top_risks
        ]
        sections.append(DocSection(heading="Top risks across the portfolio", bullets=bullets))
    else:
        sections.append(DocSection(heading="Top risks across the portfolio", paragraphs=["No portfolio-level risks identified."]))

    budget = report.get("budget_rollup") or {}
    if budget.get("available"):
        paragraphs = [f"Total budget: {budget.get('total_budget', '—')} · Total spend: {budget.get('total_spend')}"]
        bullets = [
            f"{p['project_name']}: budget {p.get('budget_amount', '—')}, spend {p.get('total_spend')}, "
            f"status {p.get('status')}"
            for p in (budget.get("projects") or [])
        ]
        sections.append(DocSection(heading="Budget", paragraphs=paragraphs, bullets=bullets))
    else:
        sections.append(DocSection(heading="Budget", paragraphs=[budget.get("reason") or "No budget rollup available."]))

    return sections


def build_project_status_doc_sections(
    project_name: str, status: dict | None, open_risks: list[dict], open_issues: list[dict],
) -> list[DocSection]:
    sections: list[DocSection] = []

    if status is None:
        sections.append(DocSection(heading="Status", paragraphs=["No status report has been run for this project yet."]))
    else:
        sections.append(
            DocSection(
                heading="Status",
                paragraphs=[
                    f"Status: {status['overall_status']} · confidence: {status.get('confidence')} "
                    f"· generated {status.get('created_at')}",
                ],
            )
        )
        sections.append(DocSection(heading="Narrative", paragraphs=[status.get("narrative_summary") or ""]))
        if status.get("status_citations"):
            sections.append(DocSection(heading="Citations", bullets=list(status["status_citations"])))
        if status.get("blockers"):
            bullets = [
                f"{b['item_type']} '{b['title']}' (owner: {b.get('owner') or 'unassigned'}) "
                f"— blocked {b.get('age_days')} day(s)"
                for b in status["blockers"]
            ]
            sections.append(DocSection(heading="Blockers", bullets=bullets))
        if status.get("milestone_status"):
            bullets = [f"{m['name']}: {m['status']}" for m in status["milestone_status"]]
            sections.append(DocSection(heading="Milestones", bullets=bullets))

    if open_risks:
        bullets = [
            f"[{r['severity']}] {r['risk_description']} ({r.get('category')}, "
            f"detected {r.get('first_detected_date')}) — {r.get('suggested_action') or 'no suggested action'}"
            for r in open_risks
        ]
        sections.append(DocSection(heading="Open risks", bullets=bullets))
    else:
        sections.append(DocSection(heading="Open risks", paragraphs=["No open risks for this project."]))

    if open_issues:
        bullets = [
            f"[{i['severity']}] {i['issue_description']} ({i.get('category')}, "
            f"detected {i.get('first_detected_date')}) — {i.get('suggested_action') or 'no suggested action'}"
            for i in open_issues
        ]
        sections.append(DocSection(heading="Open issues", bullets=bullets))
    else:
        sections.append(DocSection(heading="Open issues", paragraphs=["No open issues for this project."]))

    return sections


def build_retrospective_doc_sections(retrospective: dict) -> list[DocSection]:
    sections = [DocSection(heading="Overview", paragraphs=[retrospective.get("overview") or ""])]
    lessons = retrospective.get("lessons_learned") or []
    if lessons:
        sections.append(DocSection(heading="Lessons learned", bullets=list(lessons)))
    return sections


def build_digest_doc_sections(notification: dict) -> list[DocSection]:
    body = notification.get("body") or ""
    paragraphs = [line for line in body.split("\n") if line.strip()]
    return [DocSection(paragraphs=paragraphs)]
