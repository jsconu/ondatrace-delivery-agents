"""Turn-based voice front-end for Intake -- mirrors webapp/routes/help_voice.py's exact shape and
reasoning: a single POST request/response, no persistent connection, plain sync `def` routes since
FastAPI already thread-pools them, so the blocking Deepgram/ElevenLabs/Claude calls inside never
need special async offloading. Org-scoped (require_org_access), unlike Help's per-user voice page,
since Intake itself is an org-scoped conversation.

The speech-to-text -> reply -> text-to-speech pipeline itself lives in webapp/voice_turn.py,
shared with help_voice.py; this file supplies only the Intake reply step.

Two starting points, mirroring intake.py's own new/continuing split: /new/voice has no project_id
yet (the first turn creates one); {project_id}/voice continues an existing session. Both POST
routes share _run_voice_turn and return the same JSON shape help_voice_turn does, plus
project_id/is_finalized so the client can keep talking to the SAME newly-created project on later
turns (rather than creating a fresh one each time) and hand the user off to the text project page
once a charter is confirmed -- voice has no natural place to show a static "charter summary" mid-
conversation.

Every failure mode (STT/TTS vendor failure, a missing entitlement, a bogus project_id, a generic
Claude-call failure) funnels into the SAME 200-status {"error": "..."} JSON shape rather than a
raw 4xx/5xx -- the voice JS client only ever checks `data.error`, never response.ok, matching
help_voice.js's own convention exactly.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile

from pmo_agents.entitlements import EntitlementError
from pmo_agents.intake.agent import run_intake_turn
from pmo_agents.llm_client import LLMClient
from pmo_agents.voice.stt_client import SpeechToTextClient
from pmo_agents.voice.tts_client import TextToSpeechClient
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db, get_llm_client, get_stt_client, get_tts_client, require_voice_enabled
from pmo_agents.llm_usage import ai_error_message
from webapp.templating import templates
from webapp.voice_turn import VoiceReply, VoiceTurnError, run_voice_turn

router = APIRouter(dependencies=[Depends(require_voice_enabled)])


def _run_voice_turn(conn, org_id: str, project_id: str | None, audio: UploadFile, llm_client, stt, tts) -> dict:
    def respond(transcript: str) -> VoiceReply:
        try:
            result = run_intake_turn(conn, org_id, transcript, project_id=project_id, llm_client=llm_client)
        except (EntitlementError, ValueError) as exc:
            # EntitlementError: org isn't entitled for "intake". ValueError: session.load_or_create's
            # own "no intake session found for project {id}" -- a bogus/foreign project_id. Both are
            # real, expected outcomes here, not bugs -- surfaced through the same error shape rather
            # than a raw 403/404, since this is a POST returning JSON to a fetch() caller, not a page
            # load.
            raise VoiceTurnError(str(exc)) from exc
        except Exception as exc:
            raise VoiceTurnError(ai_error_message(exc, "The assistant is temporarily unavailable. Please try again.")) from exc
        return VoiceReply(
            result["assistant_message"],
            {"project_id": result["project_id"], "is_finalized": result["is_finalized"]},
        )

    return run_voice_turn(
        audio, stt, tts, respond,
        unavailable_message="Voice is temporarily unavailable. Please try again, or type your reply instead.",
        extra_defaults={"project_id": project_id, "is_finalized": False},
    )


@router.get("/orgs/{org_id}/intake/new/voice")
def intake_new_voice_page(org_id: str, request: Request, user=Depends(require_org_access)):
    return templates.TemplateResponse(
        request, "intake_new_voice.html", {"org_id": org_id, "active_nav": "projects"},
    )


@router.post("/orgs/{org_id}/intake/new/voice/turn")
def intake_new_voice_turn(
    org_id: str, audio: UploadFile,
    user=Depends(require_org_access), conn=Depends(get_db),
    stt: SpeechToTextClient = Depends(get_stt_client),
    tts: TextToSpeechClient = Depends(get_tts_client),
    llm_client: LLMClient = Depends(get_llm_client),
):
    return _run_voice_turn(conn, org_id, None, audio, llm_client, stt, tts)


@router.get("/orgs/{org_id}/intake/{project_id}/voice")
def intake_conversation_voice_page(
    org_id: str, project_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    row = queries.fetch_intake_session_summary(conn, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no intake session found for this project")
    return templates.TemplateResponse(
        request, "intake_conversation_voice.html",
        {
            "org_id": org_id, "active_nav": "projects", "project_id": project_id,
            "is_finalized": row["status"] == "completed",
        },
    )


@router.post("/orgs/{org_id}/intake/{project_id}/voice/turn")
def intake_conversation_voice_turn(
    org_id: str, project_id: str, audio: UploadFile,
    user=Depends(require_org_access), conn=Depends(get_db),
    stt: SpeechToTextClient = Depends(get_stt_client),
    tts: TextToSpeechClient = Depends(get_tts_client),
    llm_client: LLMClient = Depends(get_llm_client),
):
    return _run_voice_turn(conn, org_id, project_id, audio, llm_client, stt, tts)
