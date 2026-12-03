"""Per-user, evidence-versioned discovery notifications.

Discovery rows may be rebuilt on each scan, including new UUIDs. Stable project
identity is derived from the suggested name / existing-project match, and a
separate evidence hash allows reflagging only when source identifiers change.

A receipt is not authorization: each read or mutation must first pass the
normal source-and-project visibility checks.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone


def identity(candidate: dict) -> str:
    name = " ".join(re.findall(r"\w+", (candidate.get("working_name") or "").casefold()))
    project = str(candidate.get("likely_project_id") or "")
    return hashlib.sha256(json.dumps([name, project]).encode()).hexdigest()


def evidence_version(candidate: dict) -> str:
    ids = sorted({str(value) for value in (candidate.get("source_message_ids") or [])})
    return hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def annotate(conn, org_id: str, user_id: str, candidates: list[dict]) -> list[dict]:
    """Return UI copies; do not store notification state on shared candidate rows."""
    if not candidates:
        return []
    rows = conn.execute(
        "SELECT candidate_key, evidence_hash, remind_after "
        "FROM project_discovery_review_receipts WHERE org_id=%s AND user_id=%s",
        (org_id, user_id),
    ).fetchall()
    receipts = {r["candidate_key"]: r for r in rows}
    now = datetime.now(timezone.utc)
    out = []
    for candidate in candidates:
        candidate = dict(candidate)
        key = identity(candidate)
        version = evidence_version(candidate)
        seen = receipts.get(key)
        if seen is None:
            is_new = True
        elif seen["remind_after"]:
            # "Remind me later" hides the flag until the date passes, then shows it again even if nothing changed.
            is_new = seen["remind_after"] <= now
        else:
            is_new = seen["evidence_hash"] != version
        candidate["is_new_detection"] = is_new
        out.append(candidate)
    return out


def acknowledge(conn, org_id: str, user_id: str, candidate: dict, remind: bool = False) -> None:
    """Mark current evidence reviewed, optionally snoozing updates for seven days.

    Must be called *after* can_review_candidate; never trust user-supplied hashes.
    """
    from datetime import timedelta
    until = datetime.now(timezone.utc) + timedelta(days=7) if remind else None
    conn.execute(
        "INSERT INTO project_discovery_review_receipts "
        "(org_id, user_id, candidate_key, evidence_hash, remind_after) "
        "VALUES (%s,%s,%s,%s,%s) "
        "ON CONFLICT (org_id,user_id,candidate_key) DO UPDATE SET "
        "evidence_hash=EXCLUDED.evidence_hash, reviewed_at=now(), "
        "remind_after=EXCLUDED.remind_after",
        (org_id, user_id, identity(candidate), evidence_version(candidate), until),
    )
