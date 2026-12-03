"""A waiting suggestion that loses its source leaves a "needs recheck" notice on Today.

When a source message a suggestion rests on is edited, deleted or has its access withdrawn, the
visibility rule hides the suggestion (source_access.py) -- its wording restates what the source said.
On its own that looks as though the issue went away. Today's scan (today_scan.run_checks) instead
records a source_recheck finding: one per project and set of sources, however many suggestions rested
on exactly those sources (suggestions with different sources can have different audiences, so they
aren't merged).

- It says only that a suggestion on this project relied on a source that changed or was withdrawn --
  no headline, value, name, date or citation from the suggestions or their sources.
- It is shown only to people who could read every source those suggestions rested on before the
  sources were retired (evidence_chain's item_readers, via message_readers(before_retirement=True)),
  so nobody learns of a suggestion they were never entitled to see.
- It resolves itself once none of its suggestions is both waiting and missing its source: each was
  accepted, rejected or deferred, or its source became readable again (it then shows as before).
- Newer evidence can settle it: when a project's new evidence is read, the model sees what the
  suggestions said (settleable) and may close the notice by quoting evidence that plainly resolves
  it (settle) -- a confirmation or a correction, never mere silence. Withdrawn-access notices are
  never offered this way; a person closes those.
- A suggestion gets a notice once. Dismissing the notice is the end of it.

Nothing here changes the suggestions or verified project state.
"""

from __future__ import annotations

import json

FINDING_TYPE = "source_recheck"
HEADLINE = "A suggestion needs rechecking"
EXPLANATION = ("It relied on a source that has since been edited, removed or had its access withdrawn, so it "
               "is no longer shown. Nothing in the project was changed.")
ACTION = "Check the current source for this project. Dismiss this once you have."

# Each waiting suggestion resting on a message that isn't current and readable as it was.
_LOST_SOURCE_SQL = """
SELECT DISTINCT scp.id AS proposal_id, scp.project_id, scp.proposed_by, scp.created_at FROM state_change_proposals scp
JOIN inbox_messages m ON m.org_id = scp.org_id
  AND (m.source_state <> 'current' OR m.access_mode = 'revoked')
  AND (m.id = scp.inbox_message_id
       OR scp.evidence_refs @> jsonb_build_array(jsonb_build_object('inbox_message_id', m.id::text))
       OR scp.evidence_refs @> jsonb_build_array(jsonb_build_object('message_id', m.id::text)))
WHERE scp.org_id = %s AND scp.status = 'open' AND scp.project_id IS NOT NULL
ORDER BY scp.created_at
"""


# Each open portfolio-reasoning insight (portfolio_reasoning.py) that lost its footing: a cited source
# had its access withdrawn, or none of its cited sources is current any more. (One that only lost an
# edited or deleted duplicate keeps going on the rest; portfolio_reasoning drops that citation.)
_LOST_INSIGHT_SQL = """
SELECT f.id, f.affected_project_ids,
       ARRAY(SELECT DISTINCT m.id::text FROM jsonb_array_elements(f.evidence_refs) ref
             JOIN inbox_messages m ON m.org_id = f.org_id AND m.id::text = ref->>'inbox_message_id'
             WHERE m.access_mode = 'revoked' OR m.source_state <> 'current' ORDER BY 1) AS lost_ids
FROM portfolio_findings f
WHERE f.org_id = %s AND f.finding_type = 'portfolio_insight' AND f.status = 'open'
  AND (EXISTS (
         SELECT 1 FROM jsonb_array_elements(f.evidence_refs) ref
         JOIN inbox_messages m ON m.org_id = f.org_id AND m.id::text = ref->>'inbox_message_id'
         WHERE m.access_mode = 'revoked')
       OR NOT EXISTS (
         SELECT 1 FROM jsonb_array_elements(f.evidence_refs) ref
         JOIN inbox_messages m ON m.org_id = f.org_id AND m.id::text = ref->>'inbox_message_id'
         WHERE m.source_state = 'current'))
ORDER BY f.first_observed_at
"""


def proposal_ids(evidence_refs) -> list[str]:
    """The suggestions a source_recheck finding stands for."""
    return [str(r["recheck_proposal_id"]) for r in evidence_refs or []
            if isinstance(r, dict) and r.get("recheck_proposal_id")]


def insight_ids(evidence_refs) -> list[str]:
    """The portfolio insights a source_recheck finding stands for."""
    return [str(r["recheck_finding_id"]) for r in evidence_refs or []
            if isinstance(r, dict) and r.get("recheck_finding_id")]


def refresh(conn, org_id: str) -> dict:
    """Opens or extends a notice for suggestions that lost their source and closes the notices that no
    longer apply. Returns {"opened", "resolved"}."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("portfolio-findings:" + org_id,))
        from pmo_agents.portfolio_intelligence.evidence_chain import source_links

        # Per-source suggestions aren't on Today (portfolio reasoning decides what is), so losing
        # their source isn't Today's news either; the reasoning pass's insights get notices instead.
        from pmo_agents import portfolio_reasoning
        hidden = set(portfolio_reasoning.PER_SOURCE_PROPOSERS)
        project_of = {str(r["proposal_id"]): str(r["project_id"]) for r in conn.execute(_LOST_SOURCE_SQL, (org_id,)).fetchall()
                      if r["proposed_by"] not in hidden}
        links = source_links(conn, org_id, [("proposal", pid) for pid in project_of])
        lost: dict[str, tuple[str, str]] = {  # suggestion -> (project, its sources)
            pid: (project, ",".join(sorted({l.message_id for l in links[("proposal", pid)] if l.message_id})))
            for pid, project in project_of.items()
        }
        notices = [dict(r) for r in conn.execute(
            "SELECT id, status, evidence_refs FROM portfolio_findings WHERE org_id = %s AND finding_type = %s",
            (org_id, FINDING_TYPE),
        ).fetchall()]
        noticed = {pid for n in notices for pid in proposal_ids(n["evidence_refs"])}
        open_by_source = {
            (r.get("project_id"), r.get("recheck_sources")): n
            for n in notices if n["status"] == "open" for r in n["evidence_refs"] if r.get("recheck_sources")
        }

        groups: dict[tuple[str, str], list[str]] = {}
        for proposal_id, key in lost.items():
            if proposal_id not in noticed:
                groups.setdefault(key, []).append(proposal_id)
        opened = 0
        for (project_id, sources), new in groups.items():
            refs = [{"recheck_proposal_id": pid} for pid in new]
            existing = open_by_source.get((project_id, sources))
            if existing:
                conn.execute("UPDATE portfolio_findings SET evidence_refs = evidence_refs || %s::jsonb, "
                             "last_observed_at = now() WHERE id = %s", (json.dumps(refs), existing["id"]))
                continue
            source = {"recheck_sources": sources, "project_id": project_id}
            conn.execute(
                "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
                "affected_project_ids, evidence_refs, suggested_action) VALUES (%s, %s, 'medium', %s, %s, %s::jsonb, %s::jsonb, %s)",
                (org_id, FINDING_TYPE, HEADLINE, EXPLANATION, json.dumps([project_id]), json.dumps([source] + refs), ACTION),
            )
            opened += 1

        # Portfolio insights that lost the same sources on the same projects share one notice: two
        # insights resting on one withdrawn memo are one thing to recheck, not two identical cards.
        # (The notice's audience is the intersection over every insight behind it, so sharing can only
        # narrow who sees it.)
        rows = conn.execute(_LOST_INSIGHT_SQL, (org_id,)).fetchall()
        lost_insights = {str(r["id"]): sorted(str(x) for x in r["affected_project_ids"] or []) for r in rows}
        insight_key = {str(r["id"]): (",".join(lost_insights[str(r["id"])]), ",".join(r["lost_ids"] or []))
                       for r in rows}
        noticed_insights = {fid for n in notices for fid in insight_ids(n["evidence_refs"])}
        open_by_lost = {
            (r.get("projects"), r.get("recheck_lost")): n
            for n in notices if n["status"] == "open" for r in n["evidence_refs"] if r.get("recheck_lost")
        }
        insight_groups: dict[tuple[str, str], list[str]] = {}
        for finding_id in lost_insights:
            if finding_id not in noticed_insights:
                insight_groups.setdefault(insight_key[finding_id], []).append(finding_id)
        for (projects, lost_ids), finding_ids in insight_groups.items():
            refs = [{"recheck_finding_id": fid} for fid in finding_ids]
            existing = open_by_lost.get((projects, lost_ids))
            if existing:
                conn.execute("UPDATE portfolio_findings SET evidence_refs = evidence_refs || %s::jsonb, "
                             "last_observed_at = now() WHERE id = %s", (json.dumps(refs), existing["id"]))
                continue
            conn.execute(
                "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
                "affected_project_ids, evidence_refs, suggested_action) VALUES (%s, %s, 'medium', %s, %s, %s::jsonb, %s::jsonb, %s)",
                (org_id, FINDING_TYPE, HEADLINE, EXPLANATION, json.dumps(projects.split(",") if projects else []),
                 json.dumps([{"recheck_lost": lost_ids, "projects": projects}] + refs), ACTION),
            )
            opened += 1

        stale = [str(n["id"]) for n in notices
                 if n["status"] == "open"
                 and not any(pid in lost for pid in proposal_ids(n["evidence_refs"]))
                 and not any(fid in lost_insights for fid in insight_ids(n["evidence_refs"]))]
        if stale:
            conn.execute("UPDATE portfolio_findings SET status = 'resolved', resolved_at = now() "
                         "WHERE org_id = %s AND id = ANY(%s::uuid[])", (org_id, stale))
    return {"opened": opened, "resolved": len(stale)}


def settleable(conn, org_id: str, project_id: str | None = None) -> list[dict]:
    """Open notices that newer evidence may settle -- this project's, or the whole org's when
    project_id is None -- each {"id", "previously"}: what the suggestions or insight behind it said.
    Only notices whose sources were lost to an edit or a deletion, never to withdrawn access, and only
    where every member could read those sources before -- so the earlier wording reaches the model
    only where any member could have read it, and only so the notice can be closed (settle), never
    restated."""
    from pmo_agents.portfolio_intelligence.evidence_chain import item_readers, source_links
    from pmo_agents.source_access import EVERYONE

    notices = [dict(r) for r in conn.execute(
        "SELECT id, evidence_refs FROM portfolio_findings WHERE org_id = %s AND finding_type = %s "
        "AND status = 'open' AND (%s::text IS NULL OR affected_project_ids ? %s::text) ORDER BY first_observed_at",
        (org_id, FINDING_TYPE, project_id, project_id),
    ).fetchall()]
    if not notices:
        return []
    readers = item_readers(conn, org_id, [("finding", str(n["id"])) for n in notices])
    out = []
    for n in notices:
        pids, fids = proposal_ids(n["evidence_refs"]), insight_ids(n["evidence_refs"])
        if readers[("finding", str(n["id"]))] is not EVERYONE or not (pids or fids):
            continue
        behind = [("proposal", pid) for pid in pids] + [("finding", fid) for fid in fids]
        links = source_links(conn, org_id, behind)
        message_ids = sorted({l.message_id for ls in links.values() for l in ls if l.message_id})
        withdrawn = conn.execute(
            "SELECT 1 FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[]) AND access_mode = 'revoked'",
            (org_id, message_ids),
        ).fetchone()
        if withdrawn:
            continue
        previously = []
        if pids:
            rows = conn.execute("SELECT proposed_value FROM state_change_proposals WHERE org_id = %s AND id = ANY(%s::uuid[])",
                                (org_id, pids)).fetchall()
            previously += [str(v.get("description") or v.get("title")) for v in (r["proposed_value"] for r in rows)
                           if isinstance(v, dict) and (v.get("description") or v.get("title"))]
        if fids:
            previously += [r["headline"] for r in conn.execute(
                "SELECT headline FROM portfolio_findings WHERE org_id = %s AND id = ANY(%s::uuid[])", (org_id, fids)).fetchall()]
        if previously:
            out.append({"id": str(n["id"]), "previously": previously})
    return out


def settle(conn, org_id: str, finding_id: str, settled_by: dict) -> bool:
    """Closes a notice because newer evidence settles it; `settled_by` is the quoting evidence ref.
    The suggestions behind it stay as they are (hidden), so it never comes back."""
    row = conn.execute(
        "UPDATE portfolio_findings SET status = 'resolved', resolved_at = now(), "
        "evidence_refs = evidence_refs || %s::jsonb WHERE org_id = %s AND id = %s AND finding_type = %s "
        "AND status = 'open' RETURNING id",
        (json.dumps([{"settled_by": settled_by}]), org_id, finding_id, FINDING_TYPE),
    ).fetchone()
    return row is not None
