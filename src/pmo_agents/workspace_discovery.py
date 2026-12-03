"""Source-first discovery of the work an organization is already doing.

The inputs are messy org-level signals that individual classifiers have marked as substantial work.
This module groups those signals into candidate initiatives, proposes aliases, compares them with
existing Ondatrace projects, and surfaces ambiguity instead of forcing a project boundary.

It intentionally uses deterministic name/evidence matching first. An LLM may help interpret a
source message upstream, but it does not silently create or merge canonical projects here.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date

from pmo_agents.source_access import can_read_messages

_STOPWORDS = {
    "a", "an", "and", "for", "new", "of", "phase", "program", "project", "the", "to",
    "work", "workstream", "initiative",
}

_CONTEXT_STOPWORDS = _STOPWORDS | {
    "about", "also", "are", "been", "being", "but", "can", "could", "from", "has", "have",
    "into", "its", "need", "needs", "now", "our", "should", "still", "that", "this", "was",
    "we", "will", "with",
}


def _tokens(value: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (value or "").lower())
    return {w for w in words if w not in _STOPWORDS and len(w) > 1}


def _normalize_alias(value: str) -> str:
    return " ".join(sorted(_tokens(value)))


def _context_tokens(row: dict) -> set[str]:
    text = " ".join(
        str(row.get(key) or "")
        for key in ("body", "rationale", "suggested_name")
    ).lower()
    return {
        w for w in re.findall(r"[a-z0-9]+", text)
        if len(w) > 2 and w not in _CONTEXT_STOPWORDS
    }


def _context_similarity(left: dict, right: dict) -> float:
    a, b = _context_tokens(left), _context_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _same_work_score(left: dict, right: dict) -> float:
    """Conservative identity score using both labels and the evidence around them.

    A shared generic label token is insufficient on its own. A borderline name match can cross the
    grouping threshold only when the source evidence independently overlaps.
    """
    name_score = name_similarity(left["suggested_name"], right["suggested_name"])
    context_score = _context_similarity(left, right)
    if name_score >= 0.75:
        return name_score
    if name_score >= 0.30 and context_score >= 0.12:
        return min(0.74, name_score + min(0.30, context_score))
    return name_score


def name_similarity(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    union = a | b
    score = len(a & b) / len(union)
    left_norm = " ".join(sorted(a))
    right_norm = " ".join(sorted(b))
    if left_norm and right_norm and (left_norm in right_norm or right_norm in left_norm):
        score = max(score, 0.75)
    return round(score, 4)


def _extract_target_dates(text: str) -> list[date]:
    """Extract dates only when nearby language makes them look like delivery commitments."""
    values = []
    pattern = re.compile(
        r"(?i)\b(?:launch|go[- ]?live|target|deadline|due|ship|deliver(?:y)?|by)\b"
        r"[^.\n]{0,28}?\b(20\d{2}-\d{2}-\d{2})\b"
    )
    for raw in pattern.findall(text or ""):
        try:
            values.append(date.fromisoformat(raw))
        except ValueError:
            continue
    return values


def _cluster_suggestions(rows: list[dict], threshold: float = 0.34) -> list[list[dict]]:
    clusters: list[list[dict]] = []
    for row in rows:
        best_index = None
        best_score = 0.0
        for idx, cluster in enumerate(clusters):
            score = max(_same_work_score(row, item) for item in cluster)
            if score > best_score:
                best_score, best_index = score, idx
        if best_index is not None and best_score >= threshold:
            clusters[best_index].append(row)
        else:
            clusters.append([row])
    return clusters


def _working_name(cluster: list[dict]) -> str:
    names = [r["suggested_name"].strip() for r in cluster if r.get("suggested_name")]
    if not names:
        return "Unidentified work"
    counts = Counter(n.lower() for n in names)
    most_common = counts.most_common(1)[0][0]
    same = [n for n in names if n.lower() == most_common]
    return min(same, key=len)


def refresh_workspace_discovery(conn, org_id: str) -> dict:
    """Rebuild unreviewed candidate work from current open work signals.

    Accepted/linked/dismissed history remains intact. Only still-proposed candidates and unresolved
    discovery ambiguities are rebuilt so new evidence can change Ondatrace's hypothesis.
    """
    conn.execute(
        "DELETE FROM workspace_ambiguities WHERE org_id = %s AND status = 'open'",
        (org_id,),
    )
    conn.execute(
        "DELETE FROM discovered_work WHERE org_id = %s AND status = 'proposed'",
        (org_id,),
    )

    suggestions = conn.execute(
        """
        SELECT ps.id AS suggestion_id, ps.suggested_name, ps.rationale,
               im.id AS inbox_message_id, im.source, im.author, im.body, im.occurred_at,
               im.source_reliability, im.actor_role
        FROM project_suggestions ps
        JOIN inbox_messages im ON im.id = ps.inbox_message_id AND im.org_id = ps.org_id
        WHERE ps.org_id = %s AND im.source_state = 'current' AND im.access_mode <> 'revoked'
          AND (NOT im.is_personal OR EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = im.org_id
            AND uo.user_id = im.owner_user_id)) AND ps.status = 'open'
        ORDER BY ps.created_at
        """,
        (org_id,),
    ).fetchall()
    suggestions = [dict(r) for r in suggestions]
    if not suggestions:
        return {"candidates": 0, "ambiguities": 0}

    projects = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.id, p.project_name, p.sponsor,
                   COALESCE(
                     jsonb_agg(pa.alias ORDER BY pa.alias)
                     FILTER (WHERE pa.id IS NOT NULL),
                     '[]'::jsonb
                   ) AS aliases
            FROM projects p
            LEFT JOIN project_aliases pa ON pa.project_id = p.id
            WHERE p.org_id = %s AND p.status IN ('draft', 'finalized')
            GROUP BY p.id
            ORDER BY p.project_name
            """,
            (org_id,),
        ).fetchall()
    ]

    candidate_count = 0
    ambiguity_count = 0
    for cluster in _cluster_suggestions(suggestions):
        working_name = _working_name(cluster)
        aliases = sorted(
            {r["suggested_name"].strip() for r in cluster if r.get("suggested_name")}
        )
        evidence_confidence = (
            sum(float(r.get("source_reliability") or 0.7) for r in cluster) / len(cluster)
        )
        confidence = min(
            0.95,
            0.45 + (0.12 * min(len(cluster), 3)) + (0.25 * evidence_confidence),
        )

        sponsor_authors = [
            r["author"].strip()
            for r in cluster
            if r.get("author")
            and (r.get("actor_role") or "").lower()
            in {"sponsor", "executive sponsor", "project owner"}
        ]
        inferred_sponsor = (
            Counter(sponsor_authors).most_common(1)[0][0]
            if sponsor_authors and len(set(sponsor_authors)) == 1
            else None
        )

        dates = []
        for r in cluster:
            dates.extend(_extract_target_dates(r.get("body") or ""))
        inferred_target_date = Counter(dates).most_common(1)[0][0] if dates else None

        matches = sorted(
            [
                {
                    "id": str(p["id"]),
                    "name": p["project_name"],
                    "score": max(
                        [name_similarity(working_name, p["project_name"])]
                        + [name_similarity(working_name, alias) for alias in (p.get("aliases") or [])]
                    ),
                }
                for p in projects
            ],
            key=lambda x: x["score"],
            reverse=True,
        )
        top = matches[0] if matches else None
        second = matches[1] if len(matches) > 1 else None
        competing_match = bool(
            top
            and second
            and second["score"] >= 0.65
            and (top["score"] - second["score"]) <= 0.10
        )

        likely_project_id = None
        project_match_confidence = None
        ambiguity_reason = None
        if top and top["score"] >= 0.75 and not competing_match:
            likely_project_id = top["id"]
            project_match_confidence = top["score"]
        elif top and top["score"] >= 0.30:
            project_match_confidence = top["score"]
            if competing_match:
                ambiguity_reason = (
                    f"Could belong to either {top['name']} or {second['name']}."
                )
            else:
                ambiguity_reason = f"May already be part of {top['name']}."

        summary = " ".join(
            dict.fromkeys(r["rationale"].strip() for r in cluster if r.get("rationale"))
        )
        row = conn.execute(
            """
            INSERT INTO discovered_work (
              org_id, working_name, summary, confidence, aliases, inferred_sponsor,
              inferred_target_date, likely_project_id, project_match_confidence, ambiguity_reason, source_message_ids
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s::jsonb)
            RETURNING id
            """,
            (
                org_id,
                working_name,
                summary,
                confidence,
                json.dumps(aliases),
                inferred_sponsor,
                inferred_target_date,
                likely_project_id,
                project_match_confidence,
                ambiguity_reason,
                json.dumps(sorted({str(r["inbox_message_id"]) for r in cluster})),
            ),
        ).fetchone()
        candidate_id = str(row["id"])
        candidate_count += 1

        for evidence in cluster:
            reason = (
                "Signal classified as substantial work under the working name "
                f"{evidence['suggested_name']}."
            )
            conn.execute(
                """
                INSERT INTO discovered_work_evidence (
                  discovered_work_id, inbox_message_id, match_reason, confidence
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    candidate_id,
                    evidence["inbox_message_id"],
                    reason,
                    float(evidence.get("source_reliability") or 0.7),
                ),
            )

        if top and top["score"] >= 0.30 and likely_project_id is None:
            question = (
                f"Does '{working_name}' belong with '{top['name']}' or '{second['name']}'?"
                if competing_match and second
                else (
                    f"Is '{working_name}' the same work as existing project '{top['name']}', "
                    "or should Ondatrace keep them separate?"
                )
            )
            subject_ids = [candidate_id, top["id"]]
            if competing_match and second:
                subject_ids.append(second["id"])
            conn.execute(
                """
                INSERT INTO workspace_ambiguities (
                  org_id, ambiguity_type, subject_ids, question, evidence_refs, confidence
                )
                VALUES (%s, 'existing_project_match', %s::jsonb, %s, %s::jsonb, %s)
                """,
                (
                    org_id,
                    json.dumps(subject_ids),
                    question,
                    json.dumps(
                        [{"discovered_work_id": candidate_id}, {"project_id": top["id"]}]
                    ),
                    top["score"],
                ),
            )
            ambiguity_count += 1

    return {"candidates": candidate_count, "ambiguities": ambiguity_count}


def fetch_discovery_review(conn, org_id: str, viewer_user_id: str | None = None) -> dict:
    """Pass a viewer on every user-facing path; omitted only for trusted background work."""
    candidates = [
        dict(r)
        for r in conn.execute(
            """
            SELECT dw.*, p.project_name AS likely_project_name,
                   COUNT(dwe.inbox_message_id)::int AS evidence_count
            FROM discovered_work dw
            LEFT JOIN projects p ON p.id = dw.likely_project_id
            LEFT JOIN discovered_work_evidence dwe ON dwe.discovered_work_id = dw.id
            WHERE dw.org_id = %s AND dw.status = 'proposed'
            GROUP BY dw.id, p.project_name
            ORDER BY dw.confidence DESC, dw.created_at
            """,
            (org_id,),
        ).fetchall()
    ]
    ambiguities = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM workspace_ambiguities WHERE org_id = %s AND status = 'open' "
            "ORDER BY created_at",
            (org_id,),
        ).fetchall()
    ]
    if viewer_user_id is not None:
        candidates = [r for r in candidates if r["source_message_ids"] and
                      can_read_messages(conn, org_id, viewer_user_id, r["source_message_ids"])]
        visible = {str(r["id"]) for r in candidates}
        ambiguities = [r for r in ambiguities if r["evidence_refs"] and all(
            str(ref["discovered_work_id"]) in visible for ref in r["evidence_refs"] if ref.get("discovered_work_id")
        ) and any(ref.get("discovered_work_id") for ref in r["evidence_refs"])]
    if viewer_user_id is not None:
        from pmo_agents.project_discovery_receipts import annotate
        candidates = annotate(conn, org_id, viewer_user_id, candidates)
    return {"candidates": candidates, "ambiguities": ambiguities}


def can_review_candidate(conn, org_id: str, candidate_id: str, viewer_user_id: str) -> bool:
    import uuid
    try:
        candidate_id = str(uuid.UUID(candidate_id))
    except (ValueError, TypeError):
        return False
    row = conn.execute("SELECT source_message_ids FROM discovered_work WHERE org_id = %s AND id = %s",
                       (org_id, candidate_id)).fetchone()
    return bool(row and row["source_message_ids"] and can_read_messages(conn, org_id, viewer_user_id, row["source_message_ids"]))


def fetch_candidate_evidence(conn, org_id: str, candidate_id: str, viewer_user_id: str | None = None) -> list[dict]:
    if viewer_user_id is not None and not can_review_candidate(conn, org_id, candidate_id, viewer_user_id):
        return []
    rows = conn.execute(
        """
        SELECT im.id, im.source, im.author, im.body, im.occurred_at, im.source_url,
               dwe.match_reason, dwe.confidence
        FROM discovered_work dw
        JOIN discovered_work_evidence dwe ON dwe.discovered_work_id = dw.id
        JOIN inbox_messages im ON im.id = dwe.inbox_message_id AND im.org_id = dw.org_id
        WHERE dw.id = %s AND dw.org_id = %s
        ORDER BY COALESCE(im.occurred_at, im.created_at)
        """,
        (candidate_id, org_id),
    ).fetchall()
    return [dict(r) for r in rows]


def _close_source_suggestions(conn, candidate_id: str, suggestion_status: str) -> None:
    conn.execute(
        """
        UPDATE project_suggestions ps
        SET status = %s
        WHERE ps.status = 'open' AND ps.inbox_message_id IN (
          SELECT dwe.inbox_message_id
          FROM discovered_work_evidence dwe
          WHERE dwe.discovered_work_id = %s
        )
        """,
        (suggestion_status, candidate_id),
    )


def link_candidate_to_project(
    conn, org_id: str, candidate_id: str, project_id: str, reviewed_by: str
) -> None:
    project = conn.execute(
        "SELECT id FROM projects WHERE id = %s AND org_id = %s",
        (project_id, org_id),
    ).fetchone()
    if project is None:
        raise ValueError("project not found")

    candidate = conn.execute(
        "SELECT working_name, aliases FROM discovered_work "
        "WHERE id = %s AND org_id = %s AND status = 'proposed'",
        (candidate_id, org_id),
    ).fetchone()
    if candidate is None:
        raise ValueError("candidate not found or already reviewed")

    observed_names = {
        candidate["working_name"],
        *((candidate["aliases"] or [])),
    }
    alias_rows = []
    for alias in observed_names:
        normalized = _normalize_alias(alias)
        if not normalized:
            continue
        existing = conn.execute(
            "SELECT project_id FROM project_aliases "
            "WHERE org_id = %s AND normalized_alias = %s",
            (org_id, normalized),
        ).fetchone()
        if existing is not None and str(existing["project_id"]) != project_id:
            raise ValueError(
                f"alias {alias!r} is already verified for another project; resolve that identity first"
            )
        alias_rows.append((alias, normalized))

    result = conn.execute(
        """
        UPDATE discovered_work
        SET status = 'linked', likely_project_id = %s, project_match_confidence = 1.0,
            ambiguity_reason = NULL, updated_at = now()
        WHERE id = %s AND org_id = %s AND status = 'proposed'
        """,
        (project_id, candidate_id, org_id),
    )
    if result.rowcount == 0:
        raise ValueError("candidate not found or already reviewed")

    for alias, normalized in alias_rows:
        conn.execute(
            """
            INSERT INTO project_aliases (
              org_id, project_id, alias, normalized_alias, verified_by
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (org_id, project_id, alias) DO NOTHING
            """,
            (org_id, project_id, alias, normalized, reviewed_by),
        )

    # The candidate's source signals become the project's evidence either way -- whether the work
    # started a new project or joined an existing one -- so the chain back to the signals that
    # justified it is never cut (migration 058) and project_evidence can read them.
    conn.execute(
        """
        INSERT INTO project_evidence_links (project_id, inbox_message_id, link_type, confidence)
        SELECT %s, dwe.inbox_message_id, 'discovery', dwe.confidence
        FROM discovered_work_evidence dwe
        WHERE dwe.discovered_work_id = %s
        ON CONFLICT DO NOTHING
        """,
        (project_id, candidate_id),
    )

    _close_source_suggestions(conn, candidate_id, "started")
    conn.execute(
        """
        UPDATE workspace_ambiguities
        SET status = 'resolved',
            resolution = %s::jsonb,
            resolved_by = %s,
            resolved_at = now()
        WHERE org_id = %s AND status = 'open' AND subject_ids @> %s::jsonb
        """,
        (
            json.dumps({"resolution": "linked", "project_id": project_id}),
            reviewed_by,
            org_id,
            json.dumps([candidate_id]),
        ),
    )


def set_candidate_status(
    conn,
    org_id: str,
    candidate_id: str,
    status: str,
    reviewed_by: str | None = None,
) -> None:
    if status not in {"accepted", "dismissed"}:
        raise ValueError("invalid candidate status")
    result = conn.execute(
        "UPDATE discovered_work SET status = %s, updated_at = now() "
        "WHERE id = %s AND org_id = %s AND status = 'proposed'",
        (status, candidate_id, org_id),
    )
    if result.rowcount == 0:
        raise ValueError("candidate not found or already reviewed")
    _close_source_suggestions(
        conn,
        candidate_id,
        "started" if status == "accepted" else "dismissed",
    )
    conn.execute(
        """
        UPDATE workspace_ambiguities
        SET status = %s,
            resolution = %s::jsonb,
            resolved_by = %s,
            resolved_at = now()
        WHERE org_id = %s AND status = 'open' AND subject_ids @> %s::jsonb
        """,
        (
            "resolved" if status == "accepted" else "dismissed",
            json.dumps({"resolution": status}),
            reviewed_by,
            org_id,
            json.dumps([candidate_id]),
        ),
    )


def create_project_from_candidate(
    conn,
    org_id: str,
    candidate_id: str,
    reviewed_by: str,
) -> str:
    """Create a reviewable draft project directly from discovered work.

    The human confirms that the work is meaningful; Ondatrace carries forward what the sources already
    support. The resulting project is deliberately left in draft status so uncertain fields can be
    corrected without forcing the user through a fresh intake conversation.
    """
    candidate = conn.execute(
        """
        SELECT *
        FROM discovered_work
        WHERE id = %s AND org_id = %s AND status = 'proposed'
        """,
        (candidate_id, org_id),
    ).fetchone()
    if candidate is None:
        raise ValueError("candidate not found or already reviewed")

    # The candidate has been reviewed, but the draft is still a new project.
    # Serialize Lite limits with the INSERT; do not let discovery bypass them.
    from pmo_agents.billing.lite_policy import LiteCapability
    from pmo_agents.billing.lite_store import check_lite_write
    decision = check_lite_write(conn, org_id, LiteCapability.CREATE_PROJECT)
    if decision is not None and not decision.allowed:
        raise ValueError(decision.reason)

    confidence = {
        "project_name": "confirmed",
        "sponsor": "inferred" if candidate.get("inferred_sponsor") else "unconfirmed",
        "target_completion_date": (
            "inferred" if candidate.get("inferred_target_date") else "unconfirmed"
        ),
        "problem_statement": "inferred" if candidate.get("summary") else "unconfirmed",
    }
    project = conn.execute(
        """
        INSERT INTO projects (
          org_id, project_name, sponsor, problem_statement, target_completion_date,
          intake_confidence, status
        )
        VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'draft')
        RETURNING id
        """,
        (
            org_id,
            candidate["working_name"],
            candidate.get("inferred_sponsor"),
            candidate.get("summary"),
            (
                candidate["inferred_target_date"].isoformat()
                if candidate.get("inferred_target_date")
                else None
            ),
            json.dumps(confidence),
        ),
    ).fetchone()
    project_id = str(project["id"])

    # Reuse the same alias, evidence-link and ambiguity-resolution path as linking to an existing
    # project.
    link_candidate_to_project(conn, org_id, candidate_id, project_id, reviewed_by)
    return project_id
