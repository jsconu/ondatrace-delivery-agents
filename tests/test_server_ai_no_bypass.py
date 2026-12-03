"""AI-01: only the guarded provider clients may talk to a paid AI or speech provider.

tests/test_server_ai.py proves each client refuses to send when SERVER_AI_ENABLED is false. This keeps that true as the
code grows: nothing else may name a provider endpoint or import its SDK, so a new job, route or script cannot reach a
provider without passing through a client that calls require_server_ai()."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROVIDER = re.compile(
    r"api\.anthropic\.com|api\.openai\.com|api\.deepgram\.com|api\.elevenlabs\.io|generativelanguage\.googleapis\.com"
    r"|^\s*(import|from)\s+(anthropic|openai|elevenlabs|deepgram)\b", re.M)
GUARDED = {
    "src/pmo_agents/llm_client.py", "src/pmo_agents/llm_router.py",
    "src/pmo_agents/voice/stt_client.py", "src/pmo_agents/voice/tts_client.py",
}


def _sources():
    for folder in ("src", "webapp", "scripts", "db"):
        yield from (ROOT / folder).rglob("*.py")


def test_only_the_guarded_clients_name_a_provider():
    offenders = sorted(
        str(p.relative_to(ROOT)).replace("\\", "/") for p in _sources()
        if ".venv" not in p.parts and "node_modules" not in p.parts and PROVIDER.search(p.read_text(encoding="utf-8", errors="ignore")))
    assert set(offenders) <= GUARDED, f"New code reaches a paid provider without the server-AI guard: {set(offenders) - GUARDED}"


def test_every_guarded_client_checks_the_switch():
    for relative in GUARDED:
        assert "require_server_ai" in (ROOT / relative).read_text(encoding="utf-8"), relative
