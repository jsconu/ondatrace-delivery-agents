"""Portfolio health/attention/budget rollup view, at /orgs/{org_id}/portfolio/health.

/orgs/{org_id}/portfolio itself (the org-nav's own link target) now serves the Gantt schedule
view (webapp/routes/schedule.py::portfolio_schedule_view), which ALSO renders this same
Health/Attention/Top-risks/Budget content directly (per the user's own "no need to click down one
level" request) via webapp.queries.fetch_portfolio_health_context -- the shared fetch this route
uses too. This standalone page stays fully functional as a direct-linkable alternative, not the
only way to reach this content anymore.

Was originally read-only by design (Phase 10: "no Refresh button -- refreshing data stays a
CLI/agent-entry-point operation"), but that assumption broke the same way it did for a single
project (Phase 47.2): a user with no cron job and no CLI access has no way to ever produce a first
rollup. run-scan is the same narrow, explicit exception project_detail's own run-scan already is --
not a reversal of the read-only convention, just extended to match.
"""

from __future__ import annotations

from pmo_agents.llm_usage import AIUsageLimitError, ai_error_message

from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse

from pmo_agents import agent_config
from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.docs_export.base import DocsClient
from pmo_agents.docs_export.sections import build_portfolio_doc_sections
from pmo_agents.docs_export.tools import export_document, fetch_connections_for_user as fetch_docs_connections_for_user
from pmo_agents.entitlements import EntitlementError
from pmo_agents.gamification.levels import THEME_DISPLAY, pick_theme_quote
from pmo_agents.pdf_export.theme_icons import theme_icon_data_uri
from pmo_agents.resource_audit import record_export
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.portfolio_agent.aggregation import BUCKETS
from pmo_agents.portfolio_agent.tools import fetch_prior_portfolio_report
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db, get_google_docs_client, get_llm_client, get_pdf_renderer, get_word_docs_client
from webapp.templating import templates

router = APIRouter()

AUDIENCES = ["internal_team", "client_stakeholder", "executive", "escalation"]


@router.get("/orgs/{org_id}/portfolio/health")
def portfolio_dashboard_view(
    org_id: str, request: Request, error: str | None = None, doc_exported: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Kept as its own standalone route/template for anyone with a direct link -- the same
    Health/Attention/Top-risks/Budget content is now ALSO rendered directly on the main
    /orgs/{org_id}/portfolio page (webapp/routes/schedule.py::portfolio_schedule_view), so a
    visitor no longer has to click down a level to see it; this page isn't the only way to reach
    it anymore, just still a valid one."""
    docs_connections = fetch_docs_connections_for_user(conn, user["id"])
    return templates.TemplateResponse(
        request, "portfolio_dashboard.html",
        {
            "org_id": org_id, "active_nav": "portfolio",
            **queries.fetch_portfolio_health_context(conn, org_id),
            "error": error, "docs_connections": docs_connections, "doc_exported": doc_exported,
        },
    )


@router.post("/orgs/{org_id}/portfolio/run-scan")
def run_portfolio_scan_view(
    org_id: str, next: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    """Posted to from both the standalone Health page's own form (no `next` -- defaults back to
    itself, preserving existing behavior exactly) and the merged Portfolio/Schedule page's copy of
    this same button (`next=/orgs/{org_id}/portfolio`) -- same "next" hidden-field convention
    already used by the theme/text-size/send-mode toggles, since a single POST route can't
    otherwise know which page it was called from."""
    url = next or f"/orgs/{org_id}/portfolio/health"
    try:
        run_portfolio_rollup(conn, org_id, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=f"{url}?error={quote(str(exc))}", status_code=303)
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote(ai_error_message(exc, 'The rollup could not complete (the assistant may be temporarily unavailable). Please try again.'))}",
            status_code=303,
        )
    return RedirectResponse(url=url, status_code=303)


@router.get("/orgs/{org_id}/portfolio/reports")
def portfolio_reports_view(
    org_id: str, request: Request, approval_status: str | None = None, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    drafts = queries.list_org_level_comms_drafts(conn, org_id, approval_status)
    settings = agent_config.get_config(conn, "comms", "portfolio_cadence", org_id) or {}
    return templates.TemplateResponse(
        request, "portfolio_reports.html",
        {
            "org_id": org_id, "active_nav": "portfolio", "drafts": drafts,
            "current_filter": approval_status, "audiences": AUDIENCES, "settings": settings, "error": error,
        },
    )


@router.post("/orgs/{org_id}/portfolio/reports/settings")
def update_portfolio_comms_settings_view(
    org_id: str, cadence_days: str = Form(""), default_audience: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    config = {}
    if cadence_days.strip():
        config["cadence_days"] = int(cadence_days)
    if default_audience:
        config["default_audience"] = default_audience
    agent_config.set_config(conn, "comms", "portfolio_cadence", config, org_id=org_id)
    return RedirectResponse(url=f"/orgs/{org_id}/portfolio/reports", status_code=303)


@router.post("/orgs/{org_id}/portfolio/reports/generate")
def generate_portfolio_report_view(
    org_id: str, audience: str = Form("executive"),
    user=Depends(require_org_access), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    url = f"/orgs/{org_id}/portfolio/reports"
    latest_report = fetch_prior_portfolio_report(conn, org_id)
    if latest_report is None:
        return RedirectResponse(
            url=f"{url}?error={quote('No portfolio rollup has been run yet -- run one from the Portfolio health page first.')}",
            status_code=303,
        )

    source_refs = [{"source_type": "portfolio", "source_id": str(latest_report["id"])}]
    try:
        result = run_comms_draft(conn, org_id, source_refs, audience, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=f"{url}?error={quote(str(exc))}", status_code=303)
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote(ai_error_message(exc, 'Could not generate a report right now (the assistant may be temporarily unavailable). Please try again.'))}",
            status_code=303,
        )

    if not result.get("drafted", True):
        return RedirectResponse(url=f"{url}?error={quote(result.get('reason', 'Could not generate a report.'))}", status_code=303)
    return RedirectResponse(url=url, status_code=303)


@router.get("/orgs/{org_id}/portfolio/export.pdf")
def portfolio_export_pdf(
    org_id: str, request: Request, themed: bool = False,
    user=Depends(require_org_access), conn=Depends(get_db), pdf_renderer=Depends(get_pdf_renderer),
):
    """Reuses the exact same report/buckets context portfolio_dashboard_view already fetches --
    same data, a different (nav-free, print-oriented) template. The first non-HTML response type
    anywhere in this webapp. `themed` mirrors project_export_pdf's own toggle (off by default)."""
    report = fetch_prior_portfolio_report(conn, org_id)
    user_theme = getattr(request.state, "user_level", None)
    html = templates.get_template("portfolio_pdf.html").render(
        {
            "title": "Portfolio Report", "generated_at": datetime.now(timezone.utc),
            "report": report, "buckets": BUCKETS,
            "themed": themed and user_theme is not None,
            "theme_display": THEME_DISPLAY.get(user_theme["theme"]) if themed and user_theme else None,
            "theme_quote": pick_theme_quote(user_theme["theme"]) if themed and user_theme else None,
            "theme_icon_data_uri": theme_icon_data_uri(user_theme["theme"]) if themed and user_theme else None,
        }
    )
    pdf_bytes = pdf_renderer.render(html)
    record_export(
        conn, org_id=org_id, actor_user_id=str(user["id"]),
        object_type="portfolio", object_id=org_id,
        action="export_pdf", destination="browser",
    )
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="portfolio.pdf"'},
    )


@router.post("/orgs/{org_id}/portfolio/export-doc/{connection_id}")
def portfolio_export_doc_view(
    org_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    next_path: str | None = Form(None, alias="next"),
    google_docs_client: DocsClient = Depends(get_google_docs_client),
    word_docs_client: DocsClient = Depends(get_word_docs_client),
):
    """Exports the same report data portfolio_export_pdf already fetches into a real, editable
    Google Doc / Word doc via the current user's own connected docs account. Re-exporting updates
    the same document in place (docs_export.tools.export_document's own tracking).

    `next_path` (form field "next", same convention as run_portfolio_scan_view above) lets this
    same route serve both the standalone Health page's own export buttons (no `next` -- defaults
    back to itself) and the merged Portfolio/Schedule page's copies. Named `next_path`, not `next`,
    because this function already uses the builtin next() below."""
    url = next_path or f"/orgs/{org_id}/portfolio/health"
    connection = next(
        (c for c in fetch_docs_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        return RedirectResponse(url=f"{url}?error={quote('No such connected docs account.')}", status_code=303)

    docs_client = google_docs_client if connection["provider"] == "google" else word_docs_client
    report = fetch_prior_portfolio_report(conn, org_id)
    sections = build_portfolio_doc_sections(report, BUCKETS)
    try:
        result = export_document(
            conn, user["id"], connection_id, docs_client, "portfolio", org_id, "Portfolio Report", sections,
        )
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote('Could not export to a document. Reconnect the docs account or try again.')}",
            status_code=303,
        )
    record_export(
        conn, org_id=org_id, actor_user_id=str(user["id"]),
        object_type="portfolio", object_id=org_id,
        action="export_document", destination=connection["provider"],
    )
    return RedirectResponse(url=f"{url}?doc_exported={quote(result['external_url'] or '')}", status_code=303)
