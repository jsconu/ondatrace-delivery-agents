"""What a free (Lite) account has done in Claude so far, for Today's setup checklist.

Ondatrace cannot see inside the person's Claude, so the steps are the ones it can record: Claude was added (a
connected assistant), Claude saved an update, Claude ran a review. Counts only, never content."""

from __future__ import annotations

# The one prompt a free account is given everywhere (welcome, Today, Projects): it also sets the project up.
PROMPT_FIRST_UPDATE = (
    "Check my connected tools for my project in Ondatrace. If I don't have a project there yet, suggest one "
    "and set it up once I agree. Save what matters to Ondatrace, then review the project and tell me what "
    "needs attention."
)


def lite_setup_state(conn, org_id: str, user_id: str) -> dict:
    added = conn.execute(
        "SELECT 1 FROM mcp_grants WHERE org_id = %s AND user_id = %s AND revoked_at IS NULL LIMIT 1",
        (org_id, user_id),
    ).fetchone() is not None
    saved = conn.execute(
        "SELECT count(*) AS n, max(source_received_at) AS last_at FROM host_evidence_submissions "
        "WHERE org_id = %s AND user_id = %s", (org_id, user_id),
    ).fetchone()
    reviewed = conn.execute(
        "SELECT max(occurred_at) AS last_at FROM mcp_audit_events "
        "WHERE org_id = %s AND user_id = %s AND tool = 'submit_portfolio_findings' AND outcome = 'success'",
        (org_id, user_id),
    ).fetchone()
    steps = [
        {"key": "added", "done": added, "label": "Add Ondatrace to Claude", "href": f"/orgs/{org_id}/welcome"},
        {"key": "saved", "done": bool(saved["n"]), "label": "Claude saves its first update",
         "last_at": saved["last_at"]},
        {"key": "reviewed", "done": reviewed["last_at"] is not None, "label": "Claude runs its first review",
         "last_at": reviewed["last_at"]},
    ]
    # Two-factor login is optional on Lite but recommended, so the card suggests it until it's on.
    two_factor_on = conn.execute(
        "SELECT totp_enabled_at IS NOT NULL AS is_on FROM users WHERE id = %s", (user_id,),
    ).fetchone()
    return {"steps": steps, "complete": all(s["done"] for s in steps), "prompt": PROMPT_FIRST_UPDATE,
            "two_factor_on": bool(two_factor_on and two_factor_on["is_on"])}
