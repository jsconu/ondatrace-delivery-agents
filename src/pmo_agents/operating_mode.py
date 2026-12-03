"""Per-project "coaching vs. autonomous" posture (Phase 29). A project defaults to `autonomous`
(today's behavior, unchanged); `coaching` means it has a dedicated, actively-engaged human PM.
`coaching` carries two deliberate consequences: (1) agent-generated text reads as advisory input
for that PM rather than a directive (Phase 29, tone only -- risk_agent, status_agent, backlog_ba,
comms_agent, portfolio_agent all call apply_coaching_guidance for this); (2) the central action
policy treats coaching as a reason to queue Task Update Agent changes for human approval. Autonomous
mode can permit bounded task changes, but higher-consequence guardrails (for example customer-facing
work) can still require review. Shared across agent
packages plus the webapp, the same promotion-to-a-shared-module reasoning that moved
llm_client.py/similarity.py out of a single agent's package once multiple agents needed them.
"""

from __future__ import annotations

DEFAULT_OPERATING_MODE = "autonomous"
_VALID_MODES = ("autonomous", "coaching")

COACHING_MODE_GUIDANCE = (
    "This project has a dedicated, actively-engaged project manager. Frame findings, narrative, "
    "and suggested actions as advisory input for that PM to weigh -- never as an instruction to "
    "execute or a foregone conclusion. Where reasonable, offer the PM options or considerations "
    "rather than a single directive, and explicitly leave the final call to their judgment."
)


def fetch_operating_mode(conn, project_id: str) -> str:
    row = conn.execute(
        "SELECT operating_mode FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    return row["operating_mode"] if row else DEFAULT_OPERATING_MODE


def fetch_operating_modes_batch(conn, project_ids: list[str]) -> dict:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT id, operating_mode FROM projects WHERE id = ANY(%s)", (project_ids,)
    ).fetchall()
    modes = {str(row["id"]): row["operating_mode"] for row in rows}
    return {pid: modes.get(pid, DEFAULT_OPERATING_MODE) for pid in project_ids}


def set_operating_mode(conn, project_id: str, operating_mode: str) -> dict:
    if operating_mode not in _VALID_MODES:
        return {"updated": False, "error": "operating_mode must be 'autonomous' or 'coaching'"}
    result = conn.execute(
        "UPDATE projects SET operating_mode = %s WHERE id = %s", (operating_mode, project_id)
    )
    return {"updated": result.rowcount > 0}


def apply_coaching_guidance(system_prompt: str, operating_mode: str) -> str:
    if operating_mode == "coaching":
        return f"{system_prompt}\n\n{COACHING_MODE_GUIDANCE}"
    return system_prompt
