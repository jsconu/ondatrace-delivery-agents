"""Turn-based voice front-end for the Help bot (Phase 42, revised 2026-09-04 -- replaces an
earlier realtime/WebSocket design that was backtracked before shipping). No org_id anywhere, same
as the typed /help route -- this is a per-user conversation, not org-/project-scoped. No
entitlement gate either, matching the Help bot's own existing no-gate design (Phase 35): voice is
a presentation layer on an already-free capability, not a new purchasable one.

A single POST request/response, not a persistent connection -- every route in this file is a
plain `def`, exactly like every other route in this app (webapp/routes/help.py's own
help_submit included). FastAPI already runs a sync route handler in its own thread pool
automatically, which is why the blocking Deepgram/ElevenLabs/Claude calls inside help_voice_turn
never need special async offloading -- unlike the realtime design this replaced, there is no
long-lived connection here to starve the DB pool or freeze an event loop, so the plain,
already-existing get_db dependency is correct again.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from pmo_agents.config import settings

from pmo_agents.help_agent.agent import run_help_turn
from pmo_agents.llm_client import LLMClient
from pmo_agents.voice.stt_client import SpeechToTextClient
from pmo_agents.voice.tts_client import TextToSpeechClient
from webapp.auth import require_terms_accepted
from webapp.deps import get_db, get_llm_client, get_stt_client, get_tts_client, require_voice_enabled
from webapp.templating import templates
from webapp.voice_turn import VoiceReply, run_voice_turn

router = APIRouter(dependencies=[Depends(require_voice_enabled)])


@router.get("/help/voice")
def help_voice_page(request: Request, user=Depends(require_terms_accepted)):
    if settings.support_self_service_only or not settings.server_ai_enabled:
        return RedirectResponse(url="/support", status_code=303)
    return templates.TemplateResponse(request, "help_voice.html", {})


@router.post("/help/voice/turn")
def help_voice_turn(
    audio: UploadFile,
    user=Depends(require_terms_accepted), conn=Depends(get_db),
    stt: SpeechToTextClient = Depends(get_stt_client),
    tts: TextToSpeechClient = Depends(get_tts_client),
    llm_client: LLMClient = Depends(get_llm_client),
):
    if settings.support_self_service_only or not settings.server_ai_enabled:
        raise HTTPException(status_code=409, detail="Use /support for product help.")
    return run_voice_turn(
        audio, stt, tts,
        respond=lambda transcript: VoiceReply(
            run_help_turn(conn, user["id"], transcript, llm_client=llm_client)["assistant_message"]
        ),
        unavailable_message="Voice is temporarily unavailable. Please try again, or type your question instead.",
    )
