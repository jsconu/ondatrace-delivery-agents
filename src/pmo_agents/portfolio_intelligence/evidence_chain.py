"""What an attention item rests on: the one place that follows an item back to its source messages.

An item is a (type, id) pair -- ("finding" | "proposal" | "decision", id). Following it:
- a proposal rests on its evidence_refs and on the message it came from (inbox_message_id), whose
  wording its proposed value and rationale restate even when evidence_refs doesn't cite it;
- a decision rests on its evidence_refs and its outcome_evidence;
- a contradiction finding rests on the evidence of both competing proposals (via its
  contradiction record's claims), each labelled with the value that side claims;
- a cross-project finding also follows the relationship evidence, including personal task sources.

Both the visibility rule (who may see an item, source_access.py) and the detail page's evidence
list (attention_detail.py) read these links, so what a person is shown is exactly what was checked.
Everything is resolved in bulk: a fixed number of queries per call, however many items.
"""

from __future__ import annotations

from dataclasses import dataclass

from pmo_agents.portfolio_intelligence.claims import claim_context
from pmo_agents.source_access import message_readers, intersect_readers

Item = tuple[str, str]


@dataclass(frozen=True)
class SourceLink:
    ref: dict               # the evidence ref as stored; may name an inbox message via message_id
    context: str | None     # what this source is evidence of, e.g. "Says the launch date is 2026-10-19"

    @property
    def message_id(self) -> str | None:
        value = self.ref.get('message_id') or self.ref.get('inbox_message_id')
        return str(value) if value else None


def _refs(value) -> list[dict]:
    return [r for r in (value or []) if isinstance(r, dict)]


def _field_label(field: str | None) -> str:
    return (field or "").split(".", 1)[-1].replace("_", " ")


def _rows(conn, table: str, org_id: str, ids: list[str], columns: str) -> dict[str, dict]:
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT id, {columns} FROM {table} WHERE org_id = %s AND id = ANY(%s::uuid[])",  # noqa: S608 -- fixed names
        (org_id, ids),
    ).fetchall()
    return {str(r["id"]): dict(r) for r in rows}


def source_links(conn, org_id: str, items: list[Item]) -> dict[Item, list[SourceLink]]:
    """Every item's source links, keyed by item. An item missing from this org maps to []."""
    ids = {kind: sorted({i for k, i in items if k == kind}) for kind in ("finding", "proposal", "decision")}
    findings = _rows(conn, "portfolio_findings", org_id, ids["finding"], "evidence_refs")
    decisions = _rows(conn, "decision_records", org_id, ids["decision"], "evidence_refs, outcome_evidence")

    relationship_ids = sorted({
        str(r['relationship_id']) for f in findings.values() for r in _refs(f['evidence_refs'])
        if r.get('kind') == 'project_relationship' and r.get('relationship_id')
    })
    relationships = _rows(conn, "project_relationships", org_id, relationship_ids, "evidence_refs")
    contradiction_ids = sorted({
        str(r["contradiction_id"]) for f in findings.values() for r in _refs(f["evidence_refs"]) if r.get("contradiction_id")
    })
    contradictions = _rows(conn, "contradiction_records", org_id, contradiction_ids, "subject_type, claim_a, claim_b, claim_set")
    claim_proposal_ids = {
        str(claim["proposal_id"])
        for rec in contradictions.values()
        for claim in (list(rec.get("claim_set") or []) or [rec["claim_a"], rec["claim_b"]])
        if claim and claim.get("proposal_id")
    }
    proposals = _rows(conn, "state_change_proposals", org_id, sorted(set(ids["proposal"]) | claim_proposal_ids), "evidence_refs, inbox_message_id")

    def proposal_links(proposal_id: str, context: str | None = None) -> list[SourceLink]:
        proposal = proposals.get(proposal_id)
        if not proposal:
            return []
        links = [SourceLink(r, context) for r in _refs(proposal["evidence_refs"])]
        origin = str(proposal["inbox_message_id"]) if proposal["inbox_message_id"] else None
        if origin and origin not in {link.message_id for link in links}:
            links.append(SourceLink({"message_id": origin}, context))
        return links

    risk_evidence = {}
    for table, kind, key_column in [('risk_register', 'risk', 'risk_key'), ('issue_log', 'issue', 'issue_key')]:
        project_ids = sorted({str(r['project_id']) for f in findings.values() for r in _refs(f['evidence_refs'])
                              if r.get('kind') == kind and r.get('project_id')})
        if project_ids:
            rows = conn.execute(f"SELECT r.project_id, r.{key_column} AS key, r.evidence FROM {table} r "
                                "JOIN projects p ON p.id = r.project_id WHERE p.org_id = %s AND p.id = ANY(%s::uuid[])",
                                (org_id, project_ids)).fetchall()
            risk_evidence.update({(kind, str(r['project_id']), r['key']): _refs(r['evidence']) for r in rows})

    out: dict[Item, list[SourceLink]] = {}
    for kind, item_id in items:
        links: list[SourceLink] = []
        if kind == "proposal":
            links = proposal_links(item_id)
        elif kind == "decision" and item_id in decisions:
            d = decisions[item_id]
            links = [SourceLink(r, None) for r in _refs(d["evidence_refs"])] + [
                SourceLink(r, "Recorded as outcome evidence") for r in _refs(d["outcome_evidence"])
            ]
        elif kind == "finding" and item_id in findings:
            for ref in _refs(findings[item_id]["evidence_refs"]):
                links += [SourceLink(r, "Supports the source risk or issue") for r in
                          risk_evidence.get((ref.get('kind'), str(ref.get('project_id')), ref.get('key')), [])]
                relationship = relationships.get(str(ref.get('relationship_id')))
                if relationship:
                    links += [SourceLink(r, "Supports the confirmed project connection")
                              for r in _refs(relationship['evidence_refs'])]
                if ref.get("message_id") or ref.get("inbox_message_id") or ref.get('task_source_id') or ref.get("url") or ref.get("follow_up_review_id"):
                    links.append(SourceLink(ref, None))
                rec = contradictions.get(str(ref.get("contradiction_id")))
                if rec is None:
                    continue
                field = _field_label(rec["subject_type"])
                claims = list(rec.get("claim_set") or []) or [rec["claim_a"], rec["claim_b"]]
                for claim in claims:
                    if not claim:
                        continue
                    context = claim_context(claim) if claim.get('predicate') else f"Says the {field} is {claim.get('value')}"
                    if claim.get('claim_id'):
                        # Immutable normalized snapshots remain privacy-bearing after source/proposal deletion.
                        links += [SourceLink(r, context) for r in _refs(claim.get('evidence_refs'))]
                    if claim.get('proposal_id'):
                        links += proposal_links(str(claim['proposal_id']), context)
        unique = []
        for link in links:
            if link not in unique:
                unique.append(link)
        out[(kind, item_id)] = unique
    return out


def item_readers(conn, org_id: str, items: list[Item]) -> dict[Item, frozenset[str] | None]:
    """Who may see each item (source_access.readers): EVERYONE (None), or the set of members who can
    read every source message it rests on, intersected with personal review ownership. A link naming a message that
    isn't in this org's inbox counts as unreadable, so an unexpected reference hides the item
    rather than exposing whatever the reference carries (e.g. a stored excerpt)."""
    return resolve_item_evidence(conn, org_id, items)[1]


def resolve_item_evidence(conn, org_id: str, items: list[Item]) -> tuple[
    dict[Item, list[SourceLink]], dict[Item, frozenset[str] | None]
]:
    """Fresh source links and current audiences from one resolution of this batch.

    Callers that inspect both links and readers should use this pair instead of resolving links
    again. Nothing is cached between reads, viewers, organizations or transactions; current source,
    meeting and review permissions are still queried here. Recheck notices retain their special
    pre-retirement audience rule.
    """
    links = source_links(conn, org_id, items)
    from pmo_agents.source_access import audiences
    result = audiences(conn, org_id, {item: [l.ref for l in ls] for item, ls in links.items()})
    result.update(_recheck_readers(conn, org_id, [i for i in items if i[0] == 'finding']))
    return links, result


def item_audiences(conn, org_id: str, items: list[Item]) -> tuple[
    dict[Item, frozenset[str] | None], dict[Item, frozenset[str] | None], dict[Item, list[str]]
]:
    """(readers, takeaway readers, excerpts) for each item from one resolution of its links: who may
    see the item with its sources, who may see its takeaway only (source_access.audiences, takeaway),
    and the passages quoted from its sources (so a takeaway that repeats them can be reworded).
    Takeaway readers always include the readers. Recheck notices have no takeaway audience beyond
    their readers."""
    links = source_links(conn, org_id, items)
    from pmo_agents.source_access import audiences
    refs = {item: [l.ref for l in ls] for item, ls in links.items()}
    readers = audiences(conn, org_id, refs)
    takeaway = audiences(conn, org_id, refs, takeaway=True)
    rechecks = _recheck_readers(conn, org_id, [i for i in items if i[0] == 'finding'])
    readers.update(rechecks)
    takeaway.update(rechecks)
    excerpts = {item: [str(l.ref["excerpt"]) for l in ls if l.ref.get("excerpt")] for item, ls in links.items()}
    # Host findings can cite a note by ID and hash alone. Compare a leader's takeaway against the
    # original wording even when the model didn't attach an excerpt. These texts never leave the filter.
    eligible = {item: ls for item, ls in links.items() if takeaway[item] != readers[item]}
    mids = sorted({link.message_id for ls in eligible.values() for link in ls if link.message_id})
    if mids:
        notes = {str(r["id"]): r["body"] for r in conn.execute(
            "SELECT id, body FROM inbox_messages WHERE org_id=%s AND is_personal "
            "AND external_source='host_evidence' AND id=ANY(%s::uuid[])", (org_id, mids)).fetchall()}
        for item, ls in eligible.items():
            excerpts[item].extend(notes[l.message_id] for l in ls if l.message_id in notes)
    return readers, takeaway, excerpts


def _recheck_readers(conn, org_id: str, findings: list[Item]) -> dict[Item, frozenset[str] | None]:
    """A source_recheck notice (source_rechecks.py) carries no source text of its own, but says that
    suggestions existed: it is for the people who could read every source those suggestions rested on
    before the sources were retired. A missing suggestion fails closed."""
    from pmo_agents.portfolio_intelligence.source_rechecks import insight_ids, proposal_ids

    rows = _rows(conn, 'portfolio_findings', org_id, [i for _, i in findings], 'finding_type, evidence_refs')
    stands_for = {('finding', fid): [('proposal', p) for p in proposal_ids(r['evidence_refs'])]
                  + [('finding', f) for f in insight_ids(r['evidence_refs'])]
                  for fid, r in rows.items() if r['finding_type'] == 'source_recheck'}
    if not stands_for:
        return {}
    links = source_links(conn, org_id, sorted({x for xs in stands_for.values() for x in xs}))
    before = message_readers(conn, org_id, sorted({l.message_id for ls in links.values() for l in ls if l.message_id}),
                             before_retirement=True)
    out = {}
    for item, behind in stands_for.items():
        ls = [l for x in behind for l in links.get(x) or []]
        audiences = [before.get(l.message_id, frozenset()) for l in ls if l.message_id]
        out[item] = intersect_readers(audiences) if audiences and all(links.get(x) for x in behind) else frozenset()
    return out
