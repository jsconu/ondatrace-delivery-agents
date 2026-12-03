"""Intake Agent's conversational web UI. Unlike every other page in this app, this one
genuinely triggers a real Claude API call (via run_intake_turn) on every message a user sends --
there is no read-only alternative, since the conversation itself IS the feature (confirmed with
the user before building this). get_llm_client (webapp/deps.py) is the seam that lets the offline
test suite substitute FakeLLMClient instead of hitting the live API.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.entitlements import EntitlementError
from pmo_agents.llm_usage import ai_error_message
from pmo_agents.intake.agent import get_effective_question_tree, run_intake_turn
from pmo_agents.intake.charter import to_markdown
from pmo_agents.intake.progress import estimate_progress
from pmo_agents.intake.tools import charter_state_from_extracted
from webapp import queries
from webapp.deps import get_db, get_llm_client
from webapp.auth import require_org_access
from webapp.templating import templates

router = APIRouter()


def _conversation_url(org_id: str, project_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/intake/{project_id}"
    if error:
        url += f"?error={quote(error)}"
    return url


def _extract_chat_messages(transcript: list[dict]) -> list[dict]:
    """intake_sessions.transcript stores raw Claude API content blocks -- a role="user" entry can
    be either the stakeholder's plain-string message OR a tool-result submission (content is a
    list of blocks); a role="assistant" entry can be plain text, pure tool-use with no text, or a
    mix. Filters down to what a stakeholder should actually see: real user messages (string
    content) and assistant turns' joined text blocks (skipping pure tool-use turns entirely)."""
    messages = []
    for entry in transcript:
        role = entry.get("role")
        content = entry.get("content")
        if role == "user" and isinstance(content, str):
            messages.append({"role": "user", "text": content})
        elif role == "assistant":
            blocks = content if isinstance(content, list) else []
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            if text:
                messages.append({"role": "assistant", "text": text})
    return messages


@router.get("/orgs/{org_id}/intake/new")
def intake_new_form(
    org_id: str, request: Request, error: str | None = None, prefill: str | None = None,
    user=Depends(require_org_access),
):
    return templates.TemplateResponse(
        request, "intake_new.html",
        {"org_id": org_id, "active_nav": "projects", "error": error, "prefill": prefill},
    )


@router.post("/orgs/{org_id}/intake/new")
def intake_new_submit(
    org_id: str, request: Request, message: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    try:
        result = run_intake_turn(conn, org_id, message, project_id=None, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=f"/orgs/{org_id}/intake/new?error={quote(str(exc))}", status_code=303)
    except Exception as exc:
        return RedirectResponse(
            url=f"/orgs/{org_id}/intake/new?error={quote(ai_error_message(exc, 'The assistant is temporarily unavailable. Please try again.'))}",
            status_code=303,
        )
    return RedirectResponse(url=_conversation_url(org_id, result["project_id"]), status_code=303)


@router.get("/orgs/{org_id}/intake/{project_id}")
def intake_conversation_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    row = queries.fetch_intake_session_summary(conn, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no intake session found for this project")

    is_finalized = row["status"] == "completed"
    charter_summary = None
    progress = None
    if is_finalized:
        charter = charter_state_from_extracted(row["extracted_state"])
        charter_summary = to_markdown(charter)
    else:
        question_tree = get_effective_question_tree(conn, org_id)
        progress = estimate_progress(row["extracted_state"], question_tree)

    return templates.TemplateResponse(
        request, "intake_conversation.html",
        {
            "org_id": org_id, "active_nav": "projects", "project_id": project_id,
            "is_finalized": is_finalized,
            "messages": _extract_chat_messages(row["transcript"]),
            "open_questions": row["open_questions"], "charter_summary": charter_summary,
            "quick_replies": row["quick_replies"], "progress": progress,
            "error": error,
        },
    )


@router.post("/orgs/{org_id}/intake/{project_id}")
def intake_conversation_submit(
    org_id: str, project_id: str, request: Request, message: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    try:
        run_intake_turn(conn, org_id, message, project_id=project_id, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=_conversation_url(org_id, project_id, str(exc)), status_code=303)
    except ValueError:
        raise HTTPException(status_code=404, detail="no intake session found for this project")
    except Exception as exc:
        return RedirectResponse(
            url=_conversation_url(org_id, project_id, ai_error_message(exc, "The assistant is temporarily unavailable. Please try again.")),
            status_code=303,
        )
    return RedirectResponse(url=_conversation_url(org_id, project_id), status_code=303)
