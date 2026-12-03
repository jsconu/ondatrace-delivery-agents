"""Stored suggestion history. Authorization precedes counts, search and pagination.

No model, connector or write-back calls. Legacy rows without review metadata keep
an unknown review date; first-seen dates are used only as a stable ordering fallback.
"""
from pmo_agents.portfolio_intelligence import item_kinds

PAGE_SIZE = 25
STATUSES = {"all": "All", "completed": "Completed", "not_relevant": "Dismissed", "reviewed": "Other"}

# Every branch is organization scoped. A cursor streams candidates; only the requested
# page is retained. The visibility callback uses the same source-chain rule as Today.
SQL = """SELECT * FROM (
SELECT 'finding' AS type, id, status, headline AS search_text,
       explanation AS description, reviewed_at, reviewed_by,
       first_observed_at AS opened_at, NULL::text AS tool_status
FROM portfolio_findings WHERE org_id = %s AND """ + item_kinds.reviewed_where("finding") + """
UNION ALL
SELECT 'proposal', p.id, p.status, p.field_name || ' ' || p.proposed_value::text,
       p.rationale, p.reviewed_at, p.reviewed_by, p.created_at,
       (SELECT string_agg(DISTINCT c.status, ', ' ORDER BY c.status)
        FROM outbound_changes c WHERE c.org_id = p.org_id AND c.proposal_id = p.id)
FROM state_change_proposals p WHERE p.org_id = %s AND """ + item_kinds.reviewed_where("proposal", "p") + """
UNION ALL
SELECT 'decision', id,
       CASE WHEN status <> 'active' THEN status
            WHEN outcome_status IN ('achieved', 'improving') THEN outcome_status ELSE 'recorded' END,
       decision_text, COALESCE(outcome_summary, rationale, ''),
       CASE WHEN status IN ('superseded', 'withdrawn') THEN NULL
            WHEN outcome_status = 'not_tracked' THEN decided_at ELSE outcome_checked_at END,
       CASE WHEN status IN ('superseded', 'withdrawn') OR outcome_checked_at IS NULL THEN NULL ELSE
         (SELECT ref->>'reviewed_by' FROM jsonb_array_elements(
           CASE WHEN jsonb_typeof(outcome_evidence) = 'array' THEN outcome_evidence ELSE '[]'::jsonb END
         ) WITH ORDINALITY AS evidence(ref, position)
         WHERE ref->>'source' = 'human_review' ORDER BY position DESC LIMIT 1)
       END, created_at, NULL::text
FROM decision_records WHERE org_id = %s AND """ + item_kinds.reviewed_where("decision") + """
) history ORDER BY COALESCE(reviewed_at, opened_at) DESC, type, id
"""


def disposition(row):
    status = row["status"]
    if row["type"] == "proposal":
        label = {"accepted": "Accepted in Ondatrace", "rejected": "Not relevant",
                 "deferred": "Deferred"}.get(status, status)
        # Local approval never implies successful external execution.
        if status == "accepted":
            label += " · external update: " + (row.get("tool_status") or "not recorded")
        category = "not_relevant" if status == "rejected" else "reviewed"
    else:
        label = {"resolved": "Completed", "dismissed": "Not relevant", "achieved": "Outcome achieved",
                 "acknowledged": "Acknowledged", "improving": "Outcome improving",
                 "recorded": "Decision recorded",
                 "withdrawn": "Withdrawn", "superseded": "Superseded"}.get(status, status)
        category = ("completed" if status in {"resolved", "achieved"} else
                    "not_relevant" if status == "dismissed" else "reviewed")
    return label, category


def display_headlines(conn, org, keys):
    """The same titles as Today, for records that still exist in this organization."""
    return item_kinds.headlines(conn, org, keys)


def read(conn, org, view, *, query="", status="all", project_id=None, start=None, end=None, page=1, zone):
    """`view` is the viewer's AttentionView: it decides which rows they may see."""
    offset = (page - 1) * PAGE_SIZE
    selected, count, projects = [], 0, {}
    scope = view.narrow([project_id] if project_id else None)
    if scope == []:
        return {"items": [], "count": 0, "projects": [], "has_next": False}
    # Unnamed psycopg cursor fetchmany still buffers client-side. Use a server cursor
    # in a nested transaction, like the existing attention queue reader.
    from uuid import uuid4
    with conn.transaction(), conn.cursor(name="history_" + uuid4().hex) as cursor:
        cursor.execute(SQL, (org, org, org))
        while rows := cursor.fetchmany(100):
            keys = [(r["type"], str(r["id"])) for r in rows]
            visible, only_you = view.visibility(keys)
            pids = item_kinds.item_projects(conn, org, sorted(visible))
            headlines = display_headlines(conn, org, sorted(visible))
            all_pids = sorted({p for ids in pids.values() for p in ids})
            names = {str(r["id"]): r["project_name"] for r in conn.execute(
                "SELECT id, project_name FROM projects WHERE org_id = %s AND id = ANY(%s::uuid[])",
                (org, all_pids),
            ).fetchall()} if all_pids else {}
            for row in rows:
                key = (row["type"], str(row["id"]))
                if key not in visible or key not in headlines:
                    continue
                item_projects = [{"id": p, "name": names[p]} for p in sorted(pids[key]) if p in names]
                projects.update((p["id"], p) for p in item_projects)
                if scope is not None and not pids[key].intersection(scope):
                    continue
                label, category = disposition(row)
                if status != "all" and category != status:
                    continue
                # Date filters refer to the disposition date, not the scan or creation date.
                review_day = row["reviewed_at"].astimezone(zone).date() if row["reviewed_at"] else None
                if (start or end) and (review_day is None or (start and review_day < start) or (end and review_day > end)):
                    continue
                text = " ".join([headlines[key], row["search_text"], row["description"] or "", label,
                                 *(p["name"] for p in item_projects)]).casefold()
                if query.casefold() not in text:
                    continue
                if offset <= count < offset + PAGE_SIZE:
                    selected.append({**dict(row), "id": key[1], "label": label,
                                     "headline": headlines[key],
                                     "projects": item_projects, "only_you": key in only_you})
                count += 1
    # Recheck the page as a batch before returning any title or project chips.
    keys = [(r['type'], r['id']) for r in selected]
    visible = view.visibility(keys)[0] if keys else set()
    exists = display_headlines(conn, org, sorted(visible)) if visible else {}
    return {"items": [r for r in selected if (r['type'], r['id']) in exists], "count": count,
            "projects": sorted(projects.values(), key=lambda p: p["name"].casefold()),
            "has_next": count > offset + PAGE_SIZE}
