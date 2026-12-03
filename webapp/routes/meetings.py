"""Meeting transcripts: the Owner's on/off switch, adding a transcript, and placing a meeting the
Meeting Agent couldn't match to a project.

A transcript is added by upload (a .vtt, .docx or .txt file downloaded from Teams, Zoom or Google
Meet) or by pasting it. It is held only until the worker's meeting_process job reads it; then the
text is discarded and only the suggestions, each quoting its excerpt, stay -- reviewed on Today like
any other proposed change. Automatic fetching of Teams transcripts is a later step (BACKLOG item 9).

Meetings are about projects, so this area follows the Projects access toggle.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse

from pmo_agents.meeting_agent import tools
from pmo_agents.calendar_sync import tools as calendar_tools
from pmo_agents.meeting_agent.ingest import MAX_BYTES, MAX_CHARS, TranscriptFileError, transcript_text
from pmo_agents.config import settings
from pmo_agents.source_access import can_see, meeting_readers
from webapp.auth import require_org_access, require_org_owner
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _url(org_id: str, error: str | None = None, notice: str | None = None) -> str:
    url = f"/orgs/{org_id}/meetings"
    if error:
        return f"{url}?error={quote(error)}"
    if notice:
        return f"{url}?notice={quote(notice)}"
    return url


def _require_projects_access(request: Request) -> None:
    if not request.state.org_membership["can_access_projects"]:
        raise HTTPException(status_code=403, detail="You do not have access to Projects for this organization.")


def _recent_meetings(conn, org_id: str, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT m.id, m.title, m.source, m.status, m.occurred_at, m.created_at, m.attribution_note, "
        "m.proposals_created, p.project_name "
        "FROM meeting_records m LEFT JOIN projects p ON p.id = m.project_id "
        "WHERE m.org_id = %s AND ((NOT m.is_personal AND m.owner_user_id IS NULL) OR m.owner_user_id=%s) "
        "ORDER BY m.created_at DESC LIMIT 20",
        (org_id,user_id),
    ).fetchall()
    return [dict(r) for r in rows]


@router.get("/orgs/{org_id}/meetings")
def meetings_view(
    org_id: str, request: Request, error: str | None = None, notice: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    projects = [
        dict(r) for r in conn.execute(
            "SELECT id, project_name FROM projects WHERE org_id = %s AND status IN ('draft', 'finalized') "
            "ORDER BY project_name", (org_id,),
        ).fetchall()
    ]
    teams_connections = [
        dict(r) for r in conn.execute(
            "SELECT c.id, c.provider_account_email, c.transcripts_enabled, "
            "COALESCE(s.enabled, false) AS transcript_sync_enabled, s.last_synced_at "
            "FROM user_calendar_connections c "
            "LEFT JOIN meeting_transcript_sync_states s ON s.connection_id = c.id AND s.org_id = %s "
            "WHERE c.user_id = %s AND c.provider = 'microsoft' ORDER BY c.created_at",
            (org_id, user["id"]),
        ).fetchall()
    ]
    from pmo_agents.meeting_platforms import tools as platform_tools
    from pmo_agents.meeting_platforms.base import PROVIDERS
    mine = {c["provider"]: c for c in platform_tools.member_connections(conn, org_id, str(user["id"]))}
    from pmo_agents import pilot_setup
    chosen_tools = pilot_setup.meeting_tools(conn, org_id) or []
    return templates.TemplateResponse(request, "meetings.html", {
        "org_id": org_id, "active_nav": "sources", "error": error, "notice": notice,
        "enabled": tools.is_meeting_analysis_enabled(conn, org_id),
        "meetings": _recent_meetings(conn, org_id, str(user['id'])), "projects": projects,
        "server_analysis_enabled":settings.server_ai_enabled,
        "teams_connections": teams_connections,
        # The tools this organization said it meets in come first.
        "platforms": sorted(({"key": k, "name": n, "connection": mine.get(k)} for k, n in PROVIDERS.items()),
                            key=lambda p: p["key"] not in chosen_tools),
    })


@router.post("/orgs/{org_id}/meetings/settings")
def meetings_settings(
    org_id: str, enabled: str = Form(...), user=Depends(require_org_owner), conn=Depends(get_db),
):
    result = tools.set_meeting_analysis_enabled(conn, org_id, enabled == "true")
    if result["meeting_analysis_enabled"]:
        return RedirectResponse(_url(org_id, notice="Meeting analysis is on."), status_code=303)
    dropped = result["transcripts_discarded"]
    note = f" {dropped} transcript{'' if dropped == 1 else 's'} waiting to be read {'was' if dropped == 1 else 'were'} deleted." if dropped else ""
    return RedirectResponse(_url(org_id, notice="Meeting analysis is off." + note), status_code=303)


@router.post("/orgs/{org_id}/meetings")
async def add_meeting(
    org_id: str, request: Request, title: str = Form(...), occurred_on: str = Form(""),
    project_id: str = Form(""), pasted: str = Form(""), file: UploadFile | None = File(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    if not tools.is_meeting_analysis_enabled(conn, org_id):
        return RedirectResponse(_url(org_id, "An Owner needs to turn meeting analysis on first."), status_code=303)
    try:
        if file is not None and file.filename:
            text = transcript_text(file.filename, await file.read(MAX_BYTES + 1))
            source = "upload"
        elif pasted.strip():
            text, source = pasted.strip(), "manual"
            if len(text)>MAX_CHARS:
                raise TranscriptFileError("That transcript is over 400,000 characters. No text was saved; upload a shorter transcript.")
        else:
            raise TranscriptFileError("Upload a transcript file or paste the text.")
        occurred_at = None
        if occurred_on:
            occurred_at = datetime.combine(date.fromisoformat(occurred_on), time(12), tzinfo=timezone.utc)
    except TranscriptFileError as exc:
        return RedirectResponse(_url(org_id, str(exc)), status_code=303)
    except ValueError:
        return RedirectResponse(_url(org_id, "That date didn't look right."), status_code=303)
    if project_id and not _project_in_org(conn, org_id, project_id):
        return RedirectResponse(_url(org_id, "That project isn't in this organization."), status_code=303)
    meeting_id = tools.stage_meeting(conn, org_id, source, title.strip()[:300] or "Meeting", text, occurred_at=occurred_at)
    if meeting_id and project_id:
        # Chosen by the person adding it, so the agent skips working out which project it's about.
        tools.set_attribution(conn, meeting_id, project_id, "human", f"chosen by {user['email']} when adding it")
    return RedirectResponse(
        _url(org_id, notice=("Added. Ask your connected assistant to review this meeting. The text stays queued until "
             "you complete that review or remove it; sources over 120,000 characters need a shorter transcript."
             if not settings.server_ai_enabled else
             "Added. Ondatrace reads it within about 15 minutes, then deletes the text. Anything it suggests shows up on Today for review.")),
        status_code=303,
    )


def _project_in_org(conn, org_id: str, project_id: str) -> bool:
    try:
        uuid.UUID(project_id)
    except ValueError:
        return False
    return conn.execute("SELECT 1 FROM projects WHERE id = %s AND org_id = %s", (project_id, org_id)).fetchone() is not None


def _meeting_id(meeting_id: str) -> str:
    try:
        uuid.UUID(meeting_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="meeting not found") from None
    return meeting_id


def _require_meeting_access(conn, org_id, user_id, meeting_id):
    audience = meeting_readers(conn,org_id,[meeting_id]).get(meeting_id,frozenset())
    if not can_see(audience,str(user_id)):
        raise HTTPException(status_code=404,detail='meeting not found')


@router.post("/orgs/{org_id}/meetings/{meeting_id}/project")
def place_meeting(
    org_id: str, meeting_id: str, request: Request, project_id: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    _require_meeting_access(conn,org_id,user['id'],_meeting_id(meeting_id))
    result = tools.attribute_meeting_by_human(conn, org_id, _meeting_id(meeting_id), project_id, user["email"])
    if not result.get("attributed"):
        return RedirectResponse(_url(org_id, "That meeting or project couldn't be found."), status_code=303)
    note = "Thanks. Ask your connected assistant to review it for that project." if not settings.server_ai_enabled else "Thanks. Ondatrace will read it for that project."
    return RedirectResponse(_url(org_id, notice=note), status_code=303)


@router.post("/orgs/{org_id}/meetings/{meeting_id}/dismiss")
def dismiss_meeting(
    org_id: str, meeting_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    _require_meeting_access(conn,org_id,user['id'],_meeting_id(meeting_id))
    tools.dismiss_meeting(conn, org_id, _meeting_id(meeting_id))
    return RedirectResponse(_url(org_id, notice="Removed, and its transcript deleted."), status_code=303)


@router.post("/orgs/{org_id}/meetings/transcript-sync/{connection_id}/enable")
def enable_teams_transcript_sync(
    org_id: str, connection_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    if not tools.is_meeting_analysis_enabled(conn, org_id):
        return RedirectResponse(_url(org_id, "An Owner needs to turn meeting analysis on first."), status_code=303)
    try:
        calendar_tools.enable_transcript_sync(conn, org_id, str(user["id"]), connection_id)
    except ValueError as exc:
        return RedirectResponse(_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(_url(org_id, notice="Teams transcript sync is on for this organization."), status_code=303)


@router.post("/orgs/{org_id}/meetings/transcript-sync/{connection_id}/disable")
def disable_teams_transcript_sync(
    org_id: str, connection_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    _require_projects_access(request)
    try:
        calendar_tools.disable_transcript_sync(conn, org_id, str(user["id"]), connection_id)
    except ValueError as exc:
        return RedirectResponse(_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(_url(org_id, notice="Teams transcript sync is off for this organization."), status_code=303)
