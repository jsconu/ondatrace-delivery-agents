"""One management Attention Queue for Today.

This is deliberately outcome-oriented: it combines portfolio findings, pending state changes and
decisions into a short queue of things that deserve a person's attention. Setup chores and source
tool artifacts remain secondary.

Called through attention_view.AttentionView, which supplies `keep`: given a page of candidate items
it returns the ones this viewer may see, and the queue keeps paging until it is full.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import closing
from itertools import islice
from uuid import uuid4

from pmo_agents.portfolio_intelligence import item_kinds
from pmo_agents.portfolio_intelligence.contradictions import constraint_title, describe_contradictions
from pmo_agents.state_change_proposals import describe_proposal


def _project_names(conn, org_id: str, project_ids: list[str]) -> dict[str, str]:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, project_ids),
    ).fetchall()
    return {str(r["id"]): r["project_name"] for r in rows}



def _customer_facing_findings(conn, org_id: str, findings: list[dict]) -> set[str]:
    """Finding ids with explicit structured customer exposure.

    This is deliberately metadata-only: customer-facing register flags and normalized semantic
    customer-commitment claims count; ranking never reinterprets prose or invents customer impact.
    """
    refs_by_finding = {}
    project_ids = set()
    contradiction_by_finding = {}
    claim_by_finding = {}
    for finding in findings:
        fid = str(finding["id"])
        refs = {
            (str(ref.get("kind")), str(ref.get("project_id")), str(ref.get("key")))
            for ref in (finding.get("evidence_refs") or [])
            if isinstance(ref, dict) and ref.get("kind") in ("risk", "issue")
            and ref.get("project_id") and ref.get("key")
        }
        if refs:
            refs_by_finding[fid] = refs
            project_ids.update(project_id for _, project_id, _ in refs)
        for ref in finding.get("evidence_refs") or []:
            if not isinstance(ref, dict):
                continue
            if ref.get("contradiction_id"):
                contradiction_by_finding.setdefault(fid, set()).add(str(ref["contradiction_id"]))
            if ref.get("kind") == "evidence_claim" and ref.get("claim_id"):
                claim_by_finding.setdefault(fid, set()).add(str(ref["claim_id"]))

    customer_facing = set()
    if project_ids:
        customer_refs = set()
        risk_rows = conn.execute(
            "SELECT r.project_id, r.risk_key AS key FROM risk_register r "
            "JOIN projects p ON p.id = r.project_id "
            "WHERE p.org_id = %s AND r.project_id = ANY(%s::uuid[]) AND r.customer_facing",
            (org_id, sorted(project_ids)),
        ).fetchall()
        customer_refs.update(("risk", str(r["project_id"]), str(r["key"])) for r in risk_rows)
        issue_rows = conn.execute(
            "SELECT i.project_id, i.issue_key AS key FROM issue_log i "
            "JOIN projects p ON p.id = i.project_id "
            "WHERE p.org_id = %s AND i.project_id = ANY(%s::uuid[]) AND i.customer_facing",
            (org_id, sorted(project_ids)),
        ).fetchall()
        customer_refs.update(("issue", str(r["project_id"]), str(r["key"])) for r in issue_rows)
        customer_facing |= {
            finding_id for finding_id, refs in refs_by_finding.items()
            if refs & customer_refs
        }

    contradiction_ids = sorted({cid for ids in contradiction_by_finding.values() for cid in ids})
    customer_contradictions = set()
    if contradiction_ids:
        rows = conn.execute(
            "SELECT id, claim_a, claim_b, claim_set FROM contradiction_records "
            "WHERE org_id = %s AND id = ANY(%s::uuid[])",
            (org_id, contradiction_ids),
        ).fetchall()
        customer_contradictions = {
            str(row["id"]) for row in rows
            if any(
                (claim or {}).get("predicate") == "committed_delivery_date"
                for claim in (list(row.get("claim_set") or []) or [row["claim_a"], row["claim_b"]])
            )
        }
    customer_facing |= {
        fid for fid, ids in contradiction_by_finding.items() if ids & customer_contradictions
    }

    claim_ids = sorted({cid for ids in claim_by_finding.values() for cid in ids})
    customer_claims = set()
    if claim_ids:
        rows = conn.execute(
            "SELECT id FROM evidence_claims WHERE org_id = %s AND id = ANY(%s::uuid[]) "
            "AND predicate = 'committed_delivery_date'",
            (org_id, claim_ids),
        ).fetchall()
        customer_claims = {str(row["id"]) for row in rows}
    customer_facing |= {
        fid for fid, ids in claim_by_finding.items() if ids & customer_claims
    }
    return customer_facing


def _redescribe_contradictions(conn, org_id: str, items: list[dict]) -> None:
    """Contradiction findings store the explanation written when they were promoted; older ones
    only said "X vs Y". Each is re-explained from its contradiction record at read time, naming
    which source says which value. The headline comes from contradiction_headline."""
    by_contradiction = {}
    for item in items:
        if item["kind"] != "contradiction":
            continue
        for ref in item.get("evidence_refs") or []:
            if isinstance(ref, dict) and ref.get("contradiction_id"):
                by_contradiction[ref["contradiction_id"]] = item
    if not by_contradiction:
        return
    records = conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND id = ANY(%s::uuid[])", (org_id, list(by_contradiction)),
    ).fetchall()
    record_by_id = {str(r["id"]): dict(r) for r in records}
    for contradiction_id, text in describe_contradictions(conn, list(record_by_id.values())).items():
        item = by_contradiction[contradiction_id]
        item["why"] = text["explanation"]
        conflict_type = record_by_id[contradiction_id].get("conflict_type") or "value"
        item["calibration_key"] = f"contradiction:{conflict_type}"


# What each Attention Queue item is, in the words the Today card uses (the eyebrow above its headline).
ATTENTION_KIND_LABELS = {
    "contradiction": "Sources disagree",
    "cross_project_impact": "Knock-on effect",
    "resource_conflict": "One person, several projects",
    "shared_risk": "Shared risk",
    "decision_needed": "Decision",
    "outcome_follow_up": "Check a past decision",
    "decision_outcome": "Check a past decision",
    "proposed_change": "Proposed change",
    "possible_connection": "Possible connection",
    "source_recheck": "Needs recheck",
    "portfolio_insight": "Needs your attention",
}


_SEVERITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def contradiction_headline(conn, org_id: str, finding: dict) -> str | None:
    """A readable headline for a contradiction finding. The stored headline was built from the raw
    subject ("project.target_completion_date: <project uuid>"); this names the field and the
    project instead. Returns None when the linked contradiction can't be found."""
    finding = {**finding, "finding_type": "contradiction", "id": finding.get("id") or "one"}
    return _contradiction_headlines(conn, org_id, [finding]).get(str(finding["id"]))


def _contradiction_headlines(conn, org_id: str, findings) -> dict[str, str]:
    """finding id -> contradiction_headline's wording, for many findings in one query."""
    refs = {}
    for f in findings:
        if f["finding_type"] != "contradiction":
            continue
        ref = next((r for r in (f["evidence_refs"] or []) if isinstance(r, dict) and r.get("contradiction_id")), None)
        if ref:
            refs.setdefault(str(ref["contradiction_id"]), []).append(str(f["id"]))
    if not refs:
        return {}
    rows = conn.execute(
        "SELECT c.id, c.subject_type, c.conflict_type, p.project_name FROM contradiction_records c "
        "LEFT JOIN projects p ON p.id = c.project_id AND p.org_id = c.org_id WHERE c.id = ANY(%s::uuid[]) AND c.org_id = %s",
        (list(refs), org_id),
    ).fetchall()
    out = {}
    for r in rows:
        if r.get('conflict_type', 'value') != 'value':
            label = constraint_title(r['conflict_type'])
            headline = f"{label}: {r['project_name']}" if r['project_name'] else label
            out.update((fid, headline) for fid in refs[str(r['id'])])
            continue
        field = r["subject_type"].split(".", 1)[-1].replace("_", " ")
        headline = f"Conflicting {field} for {r['project_name']}" if r["project_name"] else f"Conflicting {field}"
        out.update((fid, headline) for fid in refs[str(r['id'])])
    return out


Item = tuple[str, str]
Keep = Callable[[list[Item]], set[Item]]
_PAGE = 50


def _visible_pages(conn, sql: str, params: tuple, detail_type: str, keep: Keep):
    """One ordered database scan, fetched and authorized in fixed-size batches.

    The caller's transaction owns the cursor. Its candidate snapshot avoids OFFSET skips/repeats
    when earlier rows are reviewed or reprioritized. Source access is still checked on each batch
    using current queries; a cursor snapshot never snapshots or grants source permissions.
    """
    with conn.cursor(name=f'attention_{detail_type}_{uuid4().hex}', scrollable=False) as cursor:
        cursor.execute(sql, params)
        while rows := cursor.fetchmany(_PAGE):
            allowed = keep([(detail_type, str(r['id'])) for r in rows])
            visible = [dict(r) for r in rows if (detail_type, str(r['id'])) in allowed]
            if visible:
                yield visible


def _per_source_filter(per_source: bool) -> tuple[bool, list[str]]:
    """(leave per-source proposals out?, who proposes them). Portfolio reasoning decides what reaches
    Today; per-source proposals (evidence extraction, meetings) are shown only where per_source is
    asked for -- their project's page (portfolio_reasoning.py)."""
    from pmo_agents import portfolio_reasoning
    return not per_source, list(portfolio_reasoning.PER_SOURCE_PROPOSERS)


def iter_queue_batches(conn, org_id: str, keep: Keep, project_ids: list[str] | None = None,
                       per_source: bool = False):
    """All visible candidates in bounded pages, in the established per-kind tie order.

    Permissions precede descriptions, ranking and counts. Callers can select the exact best K
    without retaining every candidate; a later urgent proposal still competes with all findings.
    """
    scoped = project_ids is not None
    pids = project_ids or []
    for findings in _visible_pages(conn, """
        SELECT * FROM portfolio_findings
        WHERE org_id = %s AND """ + item_kinds.open_where("finding") + """
          AND (NOT %s OR affected_project_ids ?| %s::text[])
        ORDER BY
          CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
          decision_needed DESC,
          last_observed_at DESC,
          id
        """, (org_id, scoped, pids), "finding", keep):
        names = _project_names(conn, org_id, sorted({str(x) for row in findings for x in (row["affected_project_ids"] or [])}))
        headlines = _contradiction_headlines(conn, org_id, findings)
        customer_facing = _customer_facing_findings(conn, org_id, findings)
        review_ids = [r['follow_up_review_id'] for row in findings for r in row['evidence_refs'] if r.get('follow_up_review_id')]
        reviews = {str(r['id']): dict(r) for r in conn.execute(
            'SELECT id,entity_type,entity_id,coordination_state FROM follow_up_reviews WHERE org_id=%s AND id=ANY(%s::uuid[])',
            (org_id,review_ids)).fetchall()} if review_ids else {}
        items = []
        for row in findings:
            item = dict(row)
            item["kind"] = row["finding_type"]
            review_ref = next((r for r in row['evidence_refs'] if r.get('follow_up_review_id')), None)
            if review_ref:
                review = reviews.get(str(review_ref['follow_up_review_id']))
                if review:
                    item['shared_follow_up' if review['coordination_state'] else 'personal_follow_up'] = review

            item["why"] = row["explanation"]
            if row.get('currently_supported') is False:
                item['why'] = 'Needs recheck: the latest scan no longer supports this impact. Previously: ' + item['why']
            item["action"] = ("Review whether this impact still applies." if row.get('currently_supported') is False
                              else row["suggested_action"])
            item["project_ids"] = [str(x) for x in (row["affected_project_ids"] or [])]
            item["projects"] = [{"id": pid, "name": names.get(pid, pid)} for pid in item["project_ids"]]
            item["detail_type"] = "finding"
            item["opened_at"] = row["first_observed_at"]
            item["customer_facing"] = str(row["id"]) in customer_facing
            if row["finding_type"] == "contradiction":
                item["headline"] = headlines.get(str(row["id"])) or item["headline"]
            items.append(item)
        _redescribe_contradictions(conn, org_id, items)
        yield items

    for proposals in _visible_pages(conn, """
            SELECT scp.*, p.project_name, t.title AS target_title, t.due_date AS task_due_date,
                   COALESCE(bi.customer_facing, false) AS task_customer_facing
            FROM state_change_proposals scp
            LEFT JOIN projects p ON p.id = scp.project_id AND p.org_id = scp.org_id
            LEFT JOIN tasks t ON t.id = scp.target_id AND scp.target_type = 'task' AND t.project_id = scp.project_id
            LEFT JOIN backlog_items bi ON bi.id = t.backlog_item_id
            WHERE scp.org_id = %s AND """ + item_kinds.open_where("proposal", "scp") + """
              AND NOT (%s AND scp.proposed_by = ANY(%s))
              AND """ + item_kinds.proposal_still_observed("scp") + """
              AND (NOT %s OR """ + item_kinds.proposal_in_projects("scp") + """)
            ORDER BY scp.created_at, scp.id
            """, (org_id, *_per_source_filter(per_source), scoped, pids, pids), "proposal", keep):
        items = []
        graph_ids = [str(r['target_id']) for r in proposals if r['target_type'] == 'execution_relationship']
        graph_projects = {}
        if graph_ids:
            for r in conn.execute(
                "SELECT eg.id, eg.relationship_type, p.id AS project_id, p.project_name FROM execution_graph_relationships eg "
                "JOIN projects p ON p.id = eg.target_project_id AND p.org_id = eg.org_id "
                "WHERE eg.org_id = %s AND eg.id = ANY(%s::uuid[])", (org_id, graph_ids),
            ).fetchall():
                graph_projects[str(r['id'])] = {
                    'id': str(r['project_id']), 'name': r['project_name'],
                    'relationship_type': r['relationship_type'],
                }
        for row in proposals:
            described = describe_proposal(row)
            items.append(
                {
                    "id": str(row["id"]),
                    "kind": "possible_connection" if row["target_type"] == "execution_relationship" else "proposed_change",
                    "severity": "medium",
                    "headline": described["headline"],
                    "why": row["rationale"],
                    "action": None,
                    "detail": described["detail"],
                    "project_ids": [str(row["project_id"])] if row.get("project_id") else [],
                    "projects": ([{"id": str(row["project_id"]), "name": row["project_name"]}] if row.get("project_id") else []),
                    "proposal": row,
                    "decision_needed": False,
                    "detail_type": "proposal",
                    "opened_at": row["created_at"],
                    "today_review_on": row.get("today_review_on"),
                    "customer_facing": bool(
                        row.get("task_customer_facing")
                        or (
                            row.get("target_type") in ("risk", "issue")
                            and isinstance(row.get("proposed_value"), dict)
                            and row["proposed_value"].get("customer_facing")
                        )
                    ),
                }
            )
            other = graph_projects.get(str(row.get('target_id')))
            if other:
                items[-1]['project_ids'].append(other['id'])
                items[-1]['projects'].append({'id': other['id'], 'name': other['name']})
                relationship_type = other.get('relationship_type')
                if relationship_type:
                    items[-1]['calibration_key'] = f"possible_connection:{relationship_type}"
                if relationship_type == 'shared_commitment':
                    items[-1]['customer_facing'] = True
        yield items

    for decisions in _visible_pages(conn, """
            SELECT d.*, p.project_name
            FROM decision_records d
            LEFT JOIN projects p ON p.id = d.project_id AND p.org_id = d.org_id
            WHERE d.org_id = %s
              AND """ + item_kinds.open_where("decision", "d") + """
              AND (NOT %s OR d.project_id = ANY(%s::uuid[]))
            ORDER BY d.created_at DESC, d.id
            """, (org_id, scoped, pids), "decision", keep):
        items = []
        for row in decisions:
            tracking = row["outcome_status"] in ("pending", "mixed", "failed")
            items.append(
                {
                    "id": str(row["id"]),
                    "kind": "decision_outcome" if tracking else "decision_needed",
                    "severity": "high" if row["outcome_status"] == "failed" else "medium",
                    "headline": (
                        f"Check outcome: {row['decision_text']}"
                        if tracking else f"Decision needed: {row['decision_text']}"
                    ),
                    "why": row.get("outcome_summary") or row.get("rationale") or "Management decision requires attention.",
                    "action": "Review the evidence and outcome." if tracking else "Review and decide.",
                    "project_ids": [str(row["project_id"])] if row.get("project_id") else [],
                    "projects": ([{"id": str(row["project_id"]), "name": row["project_name"]}] if row.get("project_id") else []),
                    "decision_needed": not tracking,
                    "first_observed_at": row['decided_at'] or row['created_at'],
                    "opened_at": row['created_at'],
                    "today_review_on": row.get("today_review_on"),
                    "detail_type": "decision",
                }
            )
        yield items


def item_headline(conn, org_id: str, item_type: str, item_id: str) -> str | None:
    """A short line naming one open item, for lists that only link to it (Today's snoozed items).
    None once it's no longer open. Callers check visibility first."""
    return item_kinds.headlines(conn, org_id, [(item_type, str(item_id))], open_only=True).get(
        (item_type, str(item_id)))


def build_queue(conn, org_id: str, limit: int, keep: Keep, project_ids: list[str] | None = None) -> list[dict]:
    """Compatibility list builder in the established finding/proposal/decision order."""
    if limit <= 0:
        return []
    with closing(iter_queue_batches(conn, org_id, keep, project_ids)) as batches:
        return list(islice((item for batch in batches for item in batch), limit))

def summarize_by_project(items: Iterable[dict]) -> dict[str, dict]:
    """project id -> {"count", "decision_needed", "severity"} over queue items, so the Projects and
    Portfolio lists and Today never disagree about what needs a person. `severity` is the most
    severe item touching that project. Pass the items a viewer may see (AttentionView)."""
    summary: dict[str, dict] = {}
    for item in items:
        for pid in item["project_ids"]:
            entry = summary.setdefault(pid, {"count": 0, "decision_needed": False, "severity": "low"})
            entry["count"] += 1
            entry["decision_needed"] = entry["decision_needed"] or bool(item.get("decision_needed"))
            if _SEVERITY.get(item.get("severity"), 3) < _SEVERITY[entry["severity"]]:
                entry["severity"] = item["severity"]
    return summary


def iter_open_key_batches(conn, org_id: str, project_ids: list[str] | None = None, per_source: bool = False):
    """Bounded key pages for complete counts, ordered by (kind, id) without growing offsets."""
    reasoning, per_source_proposers = _per_source_filter(per_source)
    after_kind = after_id = None
    while True:
        rows = conn.execute(
            "SELECT * FROM (" + """
        SELECT 'finding' AS kind, id FROM portfolio_findings WHERE org_id = %(org)s
           AND """ + item_kinds.open_where("finding") + """
           AND (NOT %(scoped)s OR affected_project_ids ?| %(pids)s::text[])
        UNION ALL
        SELECT 'proposal', scp.id FROM state_change_proposals scp WHERE scp.org_id = %(org)s
           AND """ + item_kinds.open_where("proposal", "scp") + """
           AND NOT (%(reasoning)s AND scp.proposed_by = ANY(%(per_source)s))
           AND """ + item_kinds.proposal_still_observed("scp") + """
           AND (NOT %(scoped)s OR """ + item_kinds.proposal_in_projects("scp", "%(pids)s") + """)
        UNION ALL
        SELECT 'decision', id FROM decision_records WHERE org_id = %(org)s
           AND """ + item_kinds.open_where("decision") + """
           AND (NOT %(scoped)s OR project_id = ANY(%(pids)s::uuid[]))
        """ + ") candidates "
            "WHERE (%(after_kind)s::text IS NULL OR (kind, id) > (%(after_kind)s, %(after_id)s::uuid)) "
            "ORDER BY kind, id LIMIT %(page)s",
            dict(org=org_id, scoped=project_ids is not None, pids=project_ids or [],
                 reasoning=reasoning, per_source=per_source_proposers,
                 after_kind=after_kind, after_id=after_id, page=_PAGE),
        ).fetchall()
        if not rows:
            return
        yield [(r['kind'], str(r['id'])) for r in rows]
        after_kind, after_id = rows[-1]['kind'], str(rows[-1]['id'])
        if len(rows) < _PAGE:
            return


def open_item_keys(conn, org_id: str, project_ids: list[str] | None = None) -> list[Item]:
    """Compatibility helper; counts consume iter_open_key_batches instead."""
    return [item for batch in iter_open_key_batches(conn, org_id, project_ids) for item in batch]

# Item kinds that are about more than one project by nature, so a leader's Today leads with them.
_PORTFOLIO_KINDS = {"cross_project_impact", "resource_conflict", "shared_risk"}


def split_for_leader(items: Iterable[dict], lead_limit: int = 7, per_project: int = 3) -> dict:
    """A leader's Today: portfolio issues first (cross-project kinds, anything touching several
    projects or none, and decisions needed), then everything else grouped under its project, most
    items first, each project showing its first few (the rest are on the project page). `items`
    are an authorized, scored stream so counts are complete while only displayed items are retained."""
    lead_limit, per_project = max(0, lead_limit), max(0, per_project)
    lead, by_project, lead_total = [], {}, 0
    def retain(bucket, item, index, limit):
        ranking = item.get('ranking')
        key = (item.get('severity') != 'critical', -ranking['score'], index) if ranking else (0, 0, index)
        bucket.append((key, item))
        bucket.sort(key=lambda entry: entry[0])
        del bucket[max(0, limit):]
    for index, item in enumerate(items):
        pids = item["project_ids"]
        if item["kind"] in _PORTFOLIO_KINDS or len(pids) != 1 or item.get("decision_needed"):
            lead_total += 1
            retain(lead, item, index, lead_limit)
            continue
        project = item["projects"][0]
        group = by_project.setdefault(pids[0], {"id": pids[0], "name": project["name"], "count": 0, "severity": "low", "items": []})
        group["count"] += 1
        retain(group['items'], item, index, per_project)
        if _SEVERITY.get(item.get("severity"), 3) < _SEVERITY[group["severity"]]:
            group["severity"] = item["severity"]
    groups = sorted(by_project.values(), key=lambda g: (-g["count"], _SEVERITY[g["severity"]], g["name"].lower()))
    for group in groups:
        group['items'] = [item for _, item in group['items']]
    shown = min(len(lead), lead_limit) + sum(min(g["count"], per_project) for g in groups)
    return {
        "lead": [item for _, item in lead], "lead_total": lead_total, "project_groups": groups,
        "per_project": per_project, "shown": shown,
    }
