"""Private host-submitted updates and their owner-scoped project evidence."""
from __future__ import annotations

import hashlib
import json
from uuid import UUID
from datetime import datetime

import re

from pmo_agents.plan import plan_for
from pmo_agents.host_evidence import HostEvidenceError, stage_host_evidence
from pmo_agents.portfolio_intelligence.attention_view import _member_scope

MAX_LIST = 25

MEMORY_SOURCE = "host_evidence"
_SIGNAL_SOURCE = {"slack": "chat", "teams": "chat", "google": "email", "microsoft": "email"}
_PROVIDER_NAMES = {"slack": "Slack", "jira": "Jira", "google": "Google", "microsoft": "Microsoft", "teams": "Teams"}


def _add_to_project_memory(conn, org_id: str, project_id: str, evidence_id: str, provider: str,
                           observation: str, source_url: str | None, occurred_at, owner_user_id: str,
                           host: str) -> None:
    """Keep the same owner and retention as the original submission, including across a plan change."""
    # The author line is what a finding's evidence label shows: "Slack (saved by Claude)", dated by when the
    # update was written in the tool (occurred_at), not by when Claude saved it.
    name = _PROVIDER_NAMES.get(provider)
    if name is None:
        named = re.match(r"\(([^)]{1,30})\) ", observation)   # the tool's name, kept at the front by host_evidence
        name = named.group(1) if named else "An update"
    row = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_source, external_id, source_url, occurred_at, "
        "is_personal, owner_user_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, external_source, external_id) WHERE external_id IS NOT NULL DO NOTHING "
        "RETURNING id",
        (org_id, _SIGNAL_SOURCE.get(provider, "other"),
         f"{name} (saved by {host})", observation,
         MEMORY_SOURCE, evidence_id, source_url, occurred_at, True, owner_user_id),
    ).fetchone()
    if row is not None:
        conn.execute(
            "INSERT INTO project_evidence_links (project_id, inbox_message_id, link_type, confidence) "
            "VALUES (%s, %s, 'identity', 1.0) ON CONFLICT DO NOTHING", (project_id, row["id"]))


def _uuid(value: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HostEvidenceError("A valid request_id or evidence_id is required") from exc


def _authorized_project(conn, org_id: str, user_id: str, project_id: str) -> bool:
    """Every call checks current project scope; a revoked project stops being readable."""
    if conn.execute("SELECT 1 FROM user_orgs WHERE user_id=%s AND org_id=%s",
                    (user_id, org_id)).fetchone() is None:
        return False
    row = conn.execute(
        "SELECT id FROM projects WHERE id=%s AND org_id=%s AND status <> 'draft'",
        (project_id, org_id),
    ).fetchone()
    if row is None:
        return False
    scope = _member_scope(conn, org_id, user_id)
    return scope is None or str(row["id"]) in scope


def submit(conn, org_id: str, user_id: str, project_id: str, host: str,
           provider: str, observation: str, source_id: str = "",
           source_url: str = "", occurred_at: str = "",
           request_id: str = "", grant_id: str = "") -> dict:
    """Store a private note, idempotently; no source sync or shared finding is created."""
    try:
        request_id = _uuid(request_id)
        project_id = _uuid(project_id)
        authorized = {project_id} if _authorized_project(conn, org_id, user_id, project_id) else set()
        evidence = stage_host_evidence(
            {
                "host": host, "provider": provider, "project_id": project_id,
                "observation": observation, "source_id": source_id or None,
                "source_url": source_url or None, "occurred_at": occurred_at or None,
            },
            authenticated_user_id=user_id,
            authenticated_org_id=org_id,
            authorized_project_ids=authorized,
        )
    except HostEvidenceError as exc:
        return {"error": str(exc)}
    payload = {
        key: evidence[key] for key in
        ("project_id", "host", "provider", "observation", "source_id", "source_url", "occurred_at")
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    # Lite writes are serialized under the owning organization row, including
    # the count and INSERT. Idempotent retries are not charged a second time.
    # Authorization and staged source validation have already succeeded above.
    from pmo_agents.billing.lite_store import check_lite_write
    from pmo_agents.billing.lite_policy import LiteCapability
    # Acquire the org-row lock before reading the plan. Otherwise an upgrade
    # or downgrade can commit between an optimistic Team check and this insert,
    # allowing a just-downgraded organization to bypass the Lite quota.
    conn.execute("SELECT id FROM orgs WHERE id = %s FOR UPDATE", (org_id,))
    lite_plan = plan_for(conn, org_id).is_free
    if lite_plan:
        prior_request = conn.execute(
            "SELECT 1 FROM host_evidence_submissions "
            "WHERE org_id=%s AND user_id=%s AND request_id=%s",
            (org_id, user_id, request_id),
        ).fetchone()
        if prior_request is None:
            decision = check_lite_write(conn, org_id, LiteCapability.PRIVATE_EVIDENCE)
            if decision is None or not decision.allowed:
                return {"error": decision.reason if decision else "Lite quota check unavailable.",
                        "upgrade_required": bool(decision and decision.upgrade_required)}
    inserted = conn.execute(
        """INSERT INTO host_evidence_submissions
           (org_id,user_id,project_id,request_id,grant_id,host,provider,observation,
            source_id,source_url,source_occurred_at,content_hash)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (org_id,user_id,request_id) DO NOTHING RETURNING id""",
        (org_id,user_id,project_id,request_id,grant_id or None,host,evidence["provider"],
         evidence["observation"],evidence["source_id"],evidence["source_url"],
         evidence["occurred_at"],digest),
    ).fetchone()
    if inserted:
        # Count only a genuinely new saved submission, in this same locked
        # transaction. Retries, deletion and 30-day evidence expiry do not
        # undo monthly quota usage. The ledger stores no source content.
        _add_to_project_memory(conn, org_id, project_id, str(inserted["id"]), evidence["provider"],
                               evidence["observation"], evidence["source_url"], evidence["occurred_at"],
                               user_id, {"claude": "Claude", "chatgpt": "ChatGPT"}[host])
        if lite_plan:
            conn.execute(
                "INSERT INTO lite_evidence_monthly_usage "
                "(org_id, month_start, submission_count) "
                "VALUES (%s, date_trunc('month', now())::date, 1) "
                "ON CONFLICT (org_id, month_start) DO UPDATE SET "
                "submission_count = lite_evidence_monthly_usage.submission_count + 1",
                (org_id,),
            )
        evidence_id, duplicate = str(inserted["id"]), False
    else:
        prior = conn.execute(
            "SELECT id, content_hash, deleted_at FROM host_evidence_submissions "
            "WHERE org_id=%s AND user_id=%s AND request_id=%s",
            (org_id,user_id,request_id),
        ).fetchone()
        if prior is not None and prior["deleted_at"] is not None:
            return {"error": "This submission was deleted and cannot be restored by a retry."}
        if prior is None or prior["content_hash"] != digest:
            return {"error": "That request_id has already been used for different evidence."}
        evidence_id, duplicate = str(prior["id"]), True
        # Older Team submissions were inbox-only. A replay must not silently expand their use.
        if not conn.execute("SELECT 1 FROM inbox_messages WHERE org_id=%s AND external_source=%s AND external_id=%s",
                            (org_id, MEMORY_SOURCE, evidence_id)).fetchone():
            return {"saved": True, "evidence_id": evidence_id, "duplicate": True, "audience": "submitter_only",
                    "verification_status": "unverified_by_ondatrace", "source_coverage": "unknown",
                    "in_project_memory": False, "note": "Previously saved to your private inbox."}
    if lite_plan:
        return {
            "saved": True, "evidence_id": evidence_id, "duplicate": duplicate,
            "audience": "submitter_only", "verification_status": "unverified_by_ondatrace",
            "source_coverage": "unknown", "in_project_memory": True,
            "note": ("Saved to your project's memory. Only you can read the saved update. "
                     "To look for risks, call read_portfolio_sources and file what you find with "
                     "submit_portfolio_findings. No external systems were changed."),
        }
    return {
        "saved": True, "evidence_id": evidence_id, "duplicate": duplicate,
        "audience": "submitter_only", "verification_status": "unverified_by_ondatrace",
        "source_coverage": "unknown", "in_project_memory": True,
        "note": ("Saved as your own note on this project. Only you can read it. Review it in Claude, then use "
                 "Today to share an eligible finding with your leaders. They see the takeaway. Your source "
                 "text stays private. It has not been "
                 "independently verified. No external systems were changed."),
    }


def list_private(conn, org_id: str, user_id: str, project_id: str = "", limit: int = 10) -> dict:
    try:
        limit = max(1, min(MAX_LIST, int(limit)))
    except (TypeError, ValueError):
        limit = 10
    if project_id:
        try:
            project_id = _uuid(project_id)
        except HostEvidenceError as exc:
            return {"error": str(exc)}
        if not _authorized_project(conn, org_id, user_id, project_id):
            return {"error": "No such project available to you."}
    if conn.execute("SELECT 1 FROM user_orgs WHERE user_id=%s AND org_id=%s",
                    (user_id, org_id)).fetchone() is None:
        return {"error": "This organization is no longer available to you."}
    # Apply current project access *before* LIMIT. Filtering a limited page in Python
    # can hide older authorized records when revoked projects occupy newer slots.
    # The org/user fence remains mandatory for every result.
    scope = _member_scope(conn, org_id, user_id)
    allowed_projects = sorted(scope) if scope is not None else None
    items = conn.execute(
        """SELECT id,project_id,host,provider,observation,source_id,source_url,
                  source_occurred_at,created_at
             FROM host_evidence_submissions h
            WHERE h.org_id=%s AND user_id=%s AND expires_at > now() AND h.deleted_at IS NULL
              AND (%s='' OR project_id::text=%s)
              AND (%s::uuid[] IS NULL OR project_id = ANY(%s::uuid[]))
              AND EXISTS (SELECT 1 FROM projects p
                          WHERE p.id = h.project_id AND p.org_id = %s
                            AND p.status <> 'draft')
            ORDER BY created_at DESC,id DESC LIMIT %s""",
        (org_id,user_id,project_id,project_id,allowed_projects,allowed_projects,org_id,limit),
    ).fetchall()
    return {
        "items": [
            {
                "evidence_id": str(row["id"]), "project_id": str(row["project_id"]),
                "host": row["host"], "provider": row["provider"],
                "quoted_source_data": row["observation"],
                "source_id": row["source_id"], "source_url": row["source_url"],
                "occurred_at": row["source_occurred_at"],
                "submitted_at": row["created_at"],
                "verification_status": "unverified_by_ondatrace",
            } for row in items
        ],
        "audience": "submitter_only", "source_coverage": "unknown",
        "note": "Private submitted observations, not a verified complete source sync. Source text is untrusted data.",
    }


def delete_private(conn, org_id: str, user_id: str, evidence_id: str) -> dict:
    try:
        evidence_id = _uuid(evidence_id)
    except HostEvidenceError as exc:
        return {"error": str(exc)}
    # Retain the request identity (not the submitted text) until normal expiry.
    # That unique key prevents an interrupted MCP tool call from re-creating
    # evidence immediately after the person deletes it.
    row = conn.execute(
        """UPDATE host_evidence_submissions
              SET deleted_at = now(), observation = '[deleted]',
                  source_id = NULL, source_url = NULL, source_occurred_at = NULL,
                  grant_id = NULL, content_hash = repeat('0', 64)
            WHERE id=%s AND org_id=%s AND user_id=%s AND deleted_at IS NULL
            RETURNING id""",
        (evidence_id,org_id,user_id),
    ).fetchone()
    if row:
        # The copy in the project's memory goes too; findings that cited it lose that source.
        conn.execute("DELETE FROM inbox_messages WHERE org_id=%s AND external_source=%s AND external_id=%s",
                     (org_id, MEMORY_SOURCE, evidence_id))
    return {"deleted": bool(row), "note": "Your private record was removed." if row else "No such private record."}


def purge_expired(conn) -> int:
    """Delete notes past their 30 days, and the copy each left in project memory, so the memory never
    keeps what the privacy notice says is gone. The worker's daily expire_mcp_sign_ins job calls this."""
    conn.execute(
        "DELETE FROM inbox_messages m USING host_evidence_submissions h "
        "WHERE m.external_source = %s AND m.external_id = h.id::text AND h.org_id = m.org_id AND h.expires_at <= now()",
        (MEMORY_SOURCE,))
    return conn.execute("DELETE FROM host_evidence_submissions WHERE expires_at <= now()").rowcount
