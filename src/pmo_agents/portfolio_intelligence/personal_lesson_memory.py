"""Human-reviewed personal lessons derived from longitudinal patterns.

These are deliberately user-bound. A visible pattern can be accepted as background context for the
same person, rejected, or later archived. Review history is append-only. A lesson is only active in
agent context while its exact supporting pattern remains visible to that user; permission loss or
materially new evidence changes the pattern key and suspends the old lesson rather than silently
carrying stale/private knowledge forward.

Candidate families include recurring corrections on visible findings and:
- decision outcome cohorts, which summarize recorded follow-through without claiming causation;
- cross-project risk lifecycle connections, which summarize repeated lifecycle behavior without
  claiming a shared root cause.
"""
from __future__ import annotations


from hashlib import sha256


# These are review practices. A correction or its free-text note is never a project fact.
CORRECTION_GUIDANCE = {
    "already_handled": "Before raising a finding again, check the latest decision and follow-up for the same concern. Explain what still needs action.",
    "wrong_project": "Before attaching a finding to a project, verify the project against the cited record. Ask for clarification when the record could refer to more than one project.",
    "missing_context": "Before escalating a finding, check for a later update or qualification in the available evidence. Name the missing fact when it could change the decision.",
    "wrong": "Before reporting a finding, check each material claim against its cited record and distinguish a forecast from an approved change.",
}


def correction_candidates(conn, org_id, user_id):
    from pmo_agents.portfolio_intelligence import calibration
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView

    if not calibration.enabled(conn, org_id, user_id):
        return []

    # Keep the latest report per finding, including reasons that supersede an earlier correction.
    rows = conn.execute("""
        SELECT item_id, reason FROM (
            SELECT f.item_id, f.reason, f.created_at, f.id,
                   row_number() OVER (PARTITION BY f.item_id ORDER BY f.created_at DESC, f.id DESC) AS position
            FROM result_feedback f JOIN portfolio_findings p
              ON p.id = f.item_id AND p.org_id = f.org_id
            WHERE f.org_id = %s AND f.user_id = %s AND f.item_type = 'finding'
        ) latest WHERE position = 1 ORDER BY created_at DESC, id DESC LIMIT 200
    """, (org_id, user_id)).fetchall()
    relevant = [(str(r["item_id"]), r["reason"]) for r in rows if r["reason"] in CORRECTION_GUIDANCE]
    if len(relevant) < 2:
        return []
    view = AttentionView.for_member(conn, org_id, user_id)
    visible, _ = view.visibility([("finding", fid) for fid, _ in relevant])
    groups = {}
    for fid, reason in reversed(relevant):
        if ("finding", fid) in visible and not view.takeaway_only("finding", fid):
            groups.setdefault(reason, []).append(fid)
    candidates = []
    for reason, ids in groups.items():
        if len(ids) < 2:
            continue
        # More examples can corroborate the original pair without invalidating an accepted lesson.
        support = sorted(ids[:2])
        content = CORRECTION_GUIDANCE[reason]
        digest = sha256("|".join([content, *support]).encode()).hexdigest()
        key = f"correction:{reason}"
        candidates.append(dict(source_kind="correction", semantic_key=key, pattern_key=digest,
                               content=content, finding_ids=support))
    return candidates


def accepted_correction_guidance(conn, org_id, user_id):
    rows = conn.execute("""
        SELECT semantic_key, pattern_key, action FROM longitudinal_personal_lesson_reviews
        WHERE org_id=%s AND user_id=%s AND semantic_key LIKE 'correction:%%'
          AND action IN ('accepted', 'archived') ORDER BY id
    """, (org_id, user_id)).fetchall()
    latest = {r["semantic_key"]: r for r in rows}
    accepted = {r["pattern_key"] for r in latest.values() if r["action"] == "accepted"}
    if not accepted:
        return []
    return [c["content"] for c in correction_candidates(conn, org_id, user_id)
            if c["pattern_key"] in accepted]


def semantic_key(candidate: dict) -> str:
    if candidate["source_kind"] == "decision_outcome":
        pattern = candidate["pattern"]
        return f"decision_outcome:{pattern['target_type']}:{pattern['field']}"
    if candidate["source_kind"] == "risk_lifecycle":
        connection = candidate["pattern"]
        return f"risk_lifecycle:{connection['kind']}:{connection['category']}"
    raise ValueError("unsupported lesson source kind")


def candidate_content(candidate: dict) -> str:
    if candidate["source_kind"] == "decision_outcome":
        pattern = candidate["pattern"]
        field = str(pattern["field"]).replace("_", " ")
        target = str(pattern["target_type"]).replace("_", " ")
        outcomes = pattern["outcomes"]
        return (
            f"For {target} {field} changes, recorded follow-through across "
            f"{pattern['project_count']} projects included {outcomes.get('achieved', 0)} achieved, "
            f"{outcomes.get('improving', 0)} improving, {outcomes.get('mixed', 0)} mixed, and "
            f"{outcomes.get('failed', 0)} failed outcomes. Recheck the result rather than treating "
            f"approval itself as success."
        )[:500]

    connection = candidate["pattern"]
    kind = str(connection["kind"]).replace("_", " ")
    category = str(connection["category"]).replace("_", " ")
    return (
        f"Across {len(connection['projects'])} visible projects, {category} risks showed the same "
        f"{kind} lifecycle pattern. Treat that recurrence as a prompt to review assumptions, "
        f"ownership, mitigation, and follow-up earlier; do not assume the projects share a cause."
    )[:500]


def _candidate(source_kind: str, pattern: dict) -> dict:
    item = {"source_kind": source_kind, "pattern": pattern, "pattern_key": pattern["key"]}
    item["semantic_key"] = semantic_key(item)
    item["content"] = candidate_content(item)
    return item


def build_personal_lessons(
    conn,
    org_id: str,
    user_id: str,
    outcome_patterns: list[dict],
    risk_connections: list[dict] | None = None,
    *, corrections: list[dict] | None = None,
) -> dict:
    rows = conn.execute(
        """SELECT id,semantic_key,pattern_key,action,content,reason,reviewed_at
           FROM longitudinal_personal_lesson_reviews
           WHERE org_id=%s AND user_id=%s ORDER BY id""",
        (org_id, user_id),
    ).fetchall()

    rejected = {r["pattern_key"] for r in rows if r["action"] == "rejected"}
    latest_lifecycle: dict[str, dict] = {}
    for row in rows:
        if row["action"] in ("accepted", "archived"):
            latest_lifecycle[row["semantic_key"]] = dict(row)

    raw_candidates = [
        *(corrections or []),
        *(_candidate("decision_outcome", p) for p in outcome_patterns),
        *(_candidate("risk_lifecycle", p) for p in (risk_connections or [])),
    ]
    visible = {c["pattern_key"]: c for c in raw_candidates}
    active = []
    stale = []
    for state in latest_lifecycle.values():
        if state["action"] != "accepted":
            continue
        item = {
            "semantic_key": state["semantic_key"],
            "pattern_key": state["pattern_key"],
            "content": state["content"],
            "reviewed_at": state["reviewed_at"],
        }
        if state["pattern_key"] in visible:
            item["source_kind"] = visible[state["pattern_key"]]["source_kind"]
            active.append(item)
        else:
            # A paused lesson may describe evidence this person can no longer read.
            # Keep the review history in the DB, but do not echo its old wording.
            item['content'] = 'Lesson paused: supporting evidence changed or is unavailable. Review current evidence before using it.'
            stale.append(item)

    active_pairs = {(x["semantic_key"], x["pattern_key"]) for x in active}
    candidates = []
    for candidate in raw_candidates:
        if candidate["pattern_key"] in rejected:
            continue
        if (candidate["semantic_key"], candidate["pattern_key"]) in active_pairs:
            continue
        candidates.append(candidate)

    return {
        "candidates": candidates,
        "active": active,
        "stale": stale,
        "history_count": len(rows),
    }


def accept(conn, org_id: str, user_id: str, candidate: dict) -> None:
    conn.execute(
        """INSERT INTO longitudinal_personal_lesson_reviews
           (org_id,user_id,semantic_key,pattern_key,action,content)
           VALUES (%s,%s,%s,%s,'accepted',%s)""",
        (org_id, user_id, candidate["semantic_key"], candidate["pattern_key"], candidate["content"]),
    )


def reject(conn, org_id: str, user_id: str, candidate: dict, reason: str | None = None) -> None:
    conn.execute(
        """INSERT INTO longitudinal_personal_lesson_reviews
           (org_id,user_id,semantic_key,pattern_key,action,reason)
           VALUES (%s,%s,%s,%s,'rejected',%s)""",
        (org_id, user_id, candidate["semantic_key"], candidate["pattern_key"], reason),
    )


def archive(conn, org_id: str, user_id: str, lesson: dict, reason: str | None = None) -> None:
    conn.execute(
        """INSERT INTO longitudinal_personal_lesson_reviews
           (org_id,user_id,semantic_key,pattern_key,action,reason)
           VALUES (%s,%s,%s,%s,'archived',%s)""",
        (org_id, user_id, lesson["semantic_key"], lesson["pattern_key"], reason),
    )
