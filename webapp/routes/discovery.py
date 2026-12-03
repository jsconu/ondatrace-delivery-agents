"""Work discovered in connected tools: run discovery, then link, start or dismiss what it found.
Split out of daily_focus.py."""

from __future__ import annotations

from pmo_agents.llm_usage import AIUsageLimitError, ai_error_message

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from pmo_agents.analytics.tools import record_pilot_event
from pmo_agents.entitlements import EntitlementError
from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals
from pmo_agents.project_evidence import propose_from_project_evidence
from pmo_agents.workspace_discovery import (
    create_project_from_candidate,
    can_review_candidate,
    fetch_discovery_review,
    link_candidate_to_project,
    set_candidate_status,
)
from webapp.auth import require_org_access
from webapp.deps import (
    get_db, get_llm_client,
)

router = APIRouter()

@router.post("/orgs/{org_id}/discovery/{candidate_id}/acknowledge")
def acknowledge_detected_project(
    org_id: str,
    candidate_id: str,
    action: str = Form(...),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Per-person read/snooze receipt; never creates or shares a project."""
    if action not in {"reviewed", "remind"}:
        raise HTTPException(status_code=400, detail="Unknown review action")
    member_id = str(user["id"])
    if not can_review_candidate(conn, org_id, candidate_id, member_id):
        raise HTTPException(status_code=404, detail="candidate not found")
    row = conn.execute(
        "SELECT * FROM discovered_work WHERE id=%s AND org_id=%s AND status='proposed'",
        (candidate_id, org_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    from pmo_agents.project_discovery_receipts import acknowledge
    acknowledge(conn, org_id, member_id, dict(row), remind=(action == "remind"))
    return RedirectResponse(url=f"/orgs/{org_id}/today#discovered-work", status_code=303)


@router.post("/orgs/{org_id}/discovery/run")
def run_workspace_discovery_view(
    org_id: str,
    user=Depends(require_org_access),
    conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    """Classify newly synced signals and immediately rebuild candidate work for human review."""
    try:
        result = scan_inbox_for_project_signals(
            conn, org_id, max_messages=50, llm_client=llm_client
        )
    except EntitlementError as exc:
        message = quote(str(exc))
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
    except Exception as exc:
        message = quote(ai_error_message(exc, "Ondatrace could not organize the new signals right now. The source data is still saved."))
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
    if result.get("ai_pause"):
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={quote(result['ai_pause'])}", status_code=303)
    return RedirectResponse(
        url=f"/orgs/{org_id}/today?discovery={len(fetch_discovery_review(conn, org_id, str(user['id']))['candidates'])}",
        status_code=303,
    )


@router.post("/orgs/{org_id}/discovery/{candidate_id}/link")
def link_discovered_work_view(
    org_id: str,
    candidate_id: str,
    project_id: str = Form(...),
    user=Depends(require_org_access),
    conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    if not can_review_candidate(conn, org_id, candidate_id, str(user["id"])):
        raise HTTPException(status_code=404, detail="candidate not found")
    try:
        link_candidate_to_project(conn, org_id, candidate_id, project_id, user["email"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # The newly linked signals may establish risks or tasks for that project; propose them now. Never
    # blocks the link -- unread signals get a "Read source signals" button on the project page.
    try:
        propose_from_project_evidence(
            conn, org_id, project_id, llm_client=llm_client, viewer_user_id=str(user["id"])
        )
    except AIUsageLimitError as exc:
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={quote(str(exc))}#discovered-work", status_code=303)
    except Exception:  # noqa: BLE001
        pass
    return RedirectResponse(url=f"/orgs/{org_id}/today#discovered-work", status_code=303)


@router.post("/orgs/{org_id}/discovery/{candidate_id}/start")
def start_discovered_work_view(
    org_id: str,
    candidate_id: str,
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Turn confirmed discovered work into an evidence-backed draft without re-running intake."""
    if not can_review_candidate(conn, org_id, candidate_id, str(user["id"])):
        raise HTTPException(status_code=404, detail="candidate not found")
    try:
        with conn.transaction():
            project_id = create_project_from_candidate(
                conn, org_id, candidate_id, user["email"]
            )
            record_pilot_event(
                conn, org_id=org_id, user_id=str(user["id"]),
                event_name="discovered_work_draft_created",
                entity_type="project", entity_id=project_id,
                metadata={"candidate_id": candidate_id},
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        message = quote(
            "Ondatrace confirmed the source evidence but could not build the draft project right now."
        )
        return RedirectResponse(
            url=f"/orgs/{org_id}/today?error={message}", status_code=303
        )

    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{project_id}?discovered=1",
        status_code=303,
    )


@router.post("/orgs/{org_id}/discovery/{candidate_id}/dismiss")
def dismiss_discovered_work_view(
    org_id: str,
    candidate_id: str,
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    if not can_review_candidate(conn, org_id, candidate_id, str(user["id"])):
        raise HTTPException(status_code=404, detail="candidate not found")
    try:
        set_candidate_status(conn, org_id, candidate_id, "dismissed", user["email"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today#discovered-work", status_code=303)
