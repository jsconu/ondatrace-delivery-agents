"""Enter-to-send vs. click-to-send toggle for chat-style textareas (Phase 52). A plain form POST +
cookie, no JS of its own -- mirrors webapp/routes/theme.py/text_size.py's exact shape. Default
"click" preserves today's unchanged behavior for anyone who never touches the toggle. No auth
required -- a display preference, not project data.
"""

from __future__ import annotations

from fastapi import APIRouter, Form
from fastapi.responses import RedirectResponse

router = APIRouter()


@router.post("/send-mode")
def set_send_mode(send_mode: str = Form(...), next: str = Form("/orgs")):
    response = RedirectResponse(url=next, status_code=303)
    if send_mode == "enter":
        response.set_cookie("send_mode", "enter", max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax")
    else:
        response.delete_cookie("send_mode")
    return response
