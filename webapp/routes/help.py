"""In-app Help Bot's conversational web UI (Phase 35). Unlike every other page (except Intake's),
this one genuinely triggers a real Claude API call on every message sent. No org_id anywhere --
this is a per-USER conversation (help_sessions.user_id), not org- or project-scoped, so it depends
on require_terms_accepted directly rather than require_org_access.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents.help_agent.agent import run_help_turn
from pmo_agents.help_agent.session import fetch_transcript
from webapp.auth import require_terms_accepted
from webapp.deps import get_db, get_llm_client
from pmo_agents.llm_usage import ai_error_message
from webapp.templating import templates
from pmo_agents.config import settings

router = APIRouter()


def _extract_chat_messages(transcript: list[dict]) -> list[dict]:
    """Mirrors webapp/routes/intake.py's own filter of the same name (small, single-purpose,
    2 call sites -- not worth extracting a shared module for, per this codebase's own "a few
    similar lines over a premature shared abstraction" convention)."""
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


@router.get("/help")
def help_view(
    request: Request, error: str | None = None,
    user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    if settings.support_self_service_only or not settings.server_ai_enabled:
        return RedirectResponse(url="/support", status_code=303)
    transcript = fetch_transcript(conn, user["id"])
    return templates.TemplateResponse(
        request, "help.html", {"messages": _extract_chat_messages(transcript), "error": error},
    )


@router.post("/help")
def help_submit(
    request: Request, message: str = Form(...),
    user=Depends(require_terms_accepted), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    if settings.support_self_service_only or not settings.server_ai_enabled:
        return RedirectResponse(url="/support", status_code=303)
    try:
        run_help_turn(conn, user["id"], message, llm_client=llm_client)
    except Exception as exc:
        return RedirectResponse(
            url="/help?error=" + quote(ai_error_message(exc, "The assistant is temporarily unavailable. Please try again.")),
            status_code=303,
        )
    return RedirectResponse(url="/help", status_code=303)
