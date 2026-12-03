"""The three kinds of Today item -- finding, proposal, decision -- and what each one means, in one place.

Every reader of attention items asks this module rather than restating the rules:
- whether an item is still open (the queue, its counts, a snoozed item's headline) or has been
  reviewed (Today history). Reviewed is exactly "not open", so every item is in one list or the other;
- the line that names it (the same headline in the queue, history and the snoozed list);
- the projects it touches (scoping a member's view, project chips, history filters).

Visibility is not decided here: callers check it first (attention_view.AttentionView).
"""

from __future__ import annotations

ITEM_TYPES = ("finding", "proposal", "decision")

# Still waiting on a person. A decision is open while it's proposed, or while its outcome check is
# due or went badly; an active decision without outcome tracking is a recorded decision, not open.
_OPEN = {
    "finding": "{a}status = 'open'",
    "proposal": "{a}status = 'open'",
    "decision": "({a}status = 'proposed' OR {a}outcome_status IN ('pending', 'mixed', 'failed'))",
}


def open_where(kind: str, alias: str = "") -> str:
    """SQL predicate: this kind of item is still open. `alias` is the table alias, if any."""
    return _OPEN[kind].format(a=f"{alias}." if alias else "")


def reviewed_where(kind: str, alias: str = "") -> str:
    """SQL predicate: this kind of item has been handled. Always the exact complement of open."""
    return f"NOT {open_where(kind, alias)}"


def proposal_still_observed(alias: str = "scp") -> str:
    """SQL predicate: a proposed cross-project connection is still seen in the execution graph and
    hasn't been rejected under another id. Industry suggestions additionally require the
    organization's Industry insights entitlement. Other proposals always pass."""
    from pmo_agents.pilot_scope import addon_sql
    observed = (
        f"({alias}.target_type <> 'execution_relationship' OR EXISTS ("
        f"SELECT 1 FROM execution_graph_relationships eg WHERE eg.id = {alias}.target_id "
        f"AND eg.org_id = {alias}.org_id AND eg.currently_observed AND NOT EXISTS ("
        "SELECT 1 FROM execution_graph_relationships rejected WHERE rejected.org_id = eg.org_id "
        "AND rejected.identity_key = eg.identity_key AND rejected.status = 'rejected')))"
    )
    # Industry suggestions are visible only while the organization has the add-on.
    return (f"({observed} AND ({alias}.target_type <> 'industry_impact' OR "
            f"{addon_sql(alias, 'industry_watch')}))")


def proposal_in_projects(alias: str = "scp", pids_param: str = "%s") -> str:
    """SQL predicate: a proposal belongs to one of the projects, or is a connection into one."""
    return (
        f"({alias}.project_id = ANY({pids_param}::uuid[]) OR EXISTS ("
        f"SELECT 1 FROM execution_graph_relationships eg WHERE eg.id = {alias}.target_id "
        f"AND {alias}.target_type = 'execution_relationship' AND eg.org_id = {alias}.org_id "
        f"AND eg.target_project_id = ANY({pids_param}::uuid[])))"
    )


_PROJECTS_SQL = {
    "finding": "SELECT id, ARRAY(SELECT jsonb_array_elements_text(affected_project_ids)) AS pids "
               "FROM portfolio_findings WHERE id = ANY(%s::uuid[]) AND org_id = %s",
    "proposal": "SELECT scp.id, ARRAY[scp.project_id::text, eg.target_project_id::text] AS pids "
                "FROM state_change_proposals scp LEFT JOIN execution_graph_relationships eg "
                "ON eg.id = scp.target_id AND scp.target_type = 'execution_relationship' AND eg.org_id = scp.org_id "
                "WHERE scp.id = ANY(%s::uuid[]) AND scp.org_id = %s",
    "decision": "SELECT id, ARRAY[project_id::text] AS pids FROM decision_records "
                "WHERE id = ANY(%s::uuid[]) AND org_id = %s",
}


def item_projects(conn, org_id: str, items: list[tuple[str, str]]) -> dict[tuple[str, str], set[str]]:
    """The projects each item touches, in one query per kind."""
    out: dict[tuple[str, str], set[str]] = {item: set() for item in items}
    for kind, sql in _PROJECTS_SQL.items():
        ids = [i for k, i in items if k == kind]
        if ids:
            for r in conn.execute(sql, (ids, org_id)).fetchall():
                out[(kind, str(r["id"]))] = {p for p in (r["pids"] or []) if p}
    return out


def headlines(conn, org_id: str, items: list[tuple[str, str]], *, open_only: bool = False) -> dict[tuple[str, str], str]:
    """The line that names each item, as Today shows it, in one query per kind. Items that don't
    exist in this org (or, with open_only, are no longer open) are left out."""
    from pmo_agents.portfolio_intelligence.attention import _contradiction_headlines
    from pmo_agents.state_change_proposals import describe_proposal
    out: dict[tuple[str, str], str] = {}
    only_open = lambda kind, alias="": f" AND {open_where(kind, alias)}" if open_only else ""
    ids = [i for kind, i in items if kind == "finding"]
    if ids:
        rows = conn.execute("SELECT id, finding_type, headline, evidence_refs FROM portfolio_findings "
                            "WHERE org_id = %s AND id = ANY(%s::uuid[])" + only_open("finding"),
                            (org_id, ids)).fetchall()
        changed = _contradiction_headlines(conn, org_id, rows)
        out.update((("finding", str(r["id"])), changed.get(str(r["id"]), r["headline"])) for r in rows)
    ids = [i for kind, i in items if kind == "proposal"]
    if ids:
        rows = conn.execute(
            "SELECT p.id, p.target_type, p.field_name, p.proposed_value, p.current_value, p.rationale, "
            "pr.project_name, t.title AS target_title FROM state_change_proposals p "
            "LEFT JOIN projects pr ON pr.id = p.project_id AND pr.org_id = p.org_id "
            "LEFT JOIN tasks t ON t.id = p.target_id AND p.target_type = 'task' AND t.project_id = p.project_id "
            "WHERE p.org_id = %s AND p.id = ANY(%s::uuid[])" + only_open("proposal", "p"), (org_id, ids),
        ).fetchall()
        out.update((("proposal", str(r["id"])), describe_proposal(dict(r))["headline"]) for r in rows)
    ids = [i for kind, i in items if kind == "decision"]
    if ids:
        rows = conn.execute("SELECT id, decision_text FROM decision_records "
                            "WHERE org_id = %s AND id = ANY(%s::uuid[])" + only_open("decision"),
                            (org_id, ids)).fetchall()
        out.update((("decision", str(r["id"])), r["decision_text"]) for r in rows)
    return out
