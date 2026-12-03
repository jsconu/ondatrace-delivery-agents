"""Review outside-change relevance before propagating it over confirmed project connections."""
import hashlib
import json

from pmo_agents.decisions import create_decision
from pmo_agents.provenance import source_url
from pmo_agents.state_change_proposals import create_state_change_proposal


def observe(conn, org_id):
    rows = conn.execute("SELECT i.*, p.id AS project_id, p.project_name FROM industry_items i "
                        "JOIN projects p ON p.id = ANY(i.project_ids) AND p.org_id = i.org_id "
                        "WHERE i.org_id = %s AND i.status = 'open' AND p.status = 'finalized'", (org_id,)).fetchall()
    out = []
    for row in rows:
        url = source_url(row['url'])
        if not url:
            continue
        snapshot = {k: row[k] for k in ('title', 'url', 'summary', 'influence', 'why_it_matters', 'suggested_action', 'urgency')}
        key = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        out.append(dict(industry_item_id=str(row['id']), project_id=str(row['project_id']), snapshot_key=key,
                        description=f"{row['title']} may affect {row['project_name']}: {row['influence']}",
                        evidence_refs=[{'source': 'industry_research', 'industry_item_id': str(row['id']), 'url': url,
                                        'summary': row['summary'], 'evidence_status': 'inferred_summary'}]))
    return out


def refresh_industry_impacts(conn, org_id):
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('portfolio-findings:' + org_id,))
        conn.execute('UPDATE industry_project_impacts SET currently_observed = false WHERE org_id = %s', (org_id,))
        created = 0
        for item in observe(conn, org_id):
            row = conn.execute(
                "INSERT INTO industry_project_impacts (org_id, industry_item_id, project_id, snapshot_key, description, evidence_refs) "
                "VALUES (%s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT (org_id, industry_item_id, project_id, snapshot_key) "
                "DO UPDATE SET currently_observed = true, last_observed_at = now() RETURNING *",
                (org_id, item['industry_item_id'], item['project_id'], item['snapshot_key'], item['description'], json.dumps(item['evidence_refs'])),
            ).fetchone()
            rejected = conn.execute("SELECT 1 FROM industry_project_impacts WHERE org_id = %s AND industry_item_id = %s "
                                    "AND project_id = %s AND status = 'rejected'", (org_id, row['industry_item_id'], row['project_id'])).fetchone()
            existing = conn.execute("SELECT 1 FROM state_change_proposals WHERE org_id = %s AND target_type = 'industry_impact' AND target_id = %s",
                                    (org_id, row['id'])).fetchone()
            if row['status'] != 'inferred' or rejected or existing:
                continue
            create_state_change_proposal(conn, org_id=org_id, project_id=item['project_id'], target_type='industry_impact',
                target_id=str(row['id']), field_name='create', proposed_value={k: item[k] for k in ('industry_item_id', 'project_id', 'snapshot_key')},
                rationale=item['description'], evidence_refs=item['evidence_refs'], confidence=0.5,
                assumptions=['The stored research summary is an inference. Confirm relevance to this project before graph propagation.'],
                proposed_by='industry_graph')
            created += 1
        return created


def confirm_impact(conn, proposal, reviewed_by):
    from pmo_agents.state_change_execution import InvalidProposalError, StaleProposalError
    row = conn.execute('SELECT * FROM industry_project_impacts WHERE org_id = %s AND id = %s FOR UPDATE',
                       (proposal['org_id'], proposal['target_id'])).fetchone()
    if not row or row['status'] != 'inferred' or not reviewed_by.strip():
        raise InvalidProposalError('This industry impact is no longer available.')
    expected = {k: str(row[k]) for k in ('industry_item_id', 'project_id', 'snapshot_key')}
    if proposal['proposed_value'] != expected or str(proposal['project_id']) != str(row['project_id']) or proposal['evidence_refs'] != row['evidence_refs']:
        raise InvalidProposalError('The proposal does not match its evidence snapshot.')
    if conn.execute("SELECT 1 FROM industry_project_impacts WHERE org_id = %s AND industry_item_id = %s AND project_id = %s AND status = 'rejected'",
                    (row['org_id'], row['industry_item_id'], row['project_id'])).fetchone():
        raise InvalidProposalError('A reviewer rejected this relevance link.')
    if not any(all(item[k] == expected[k] for k in expected) for item in observe(conn, str(row['org_id']))):
        raise StaleProposalError('The research item or project match changed. Review the current evidence.')
    conn.execute("UPDATE industry_project_impacts SET status = 'verified', reviewed_by = %s, reviewed_at = now() WHERE id = %s",
                 (reviewed_by, row['id']))
    return {'industry_impact_id': str(row['id'])}


def record_review(conn, proposal, status, actor, reason):
    row = conn.execute('SELECT * FROM industry_project_impacts WHERE org_id = %s AND id = %s FOR UPDATE',
                       (proposal['org_id'], proposal['target_id'])).fetchone()
    if not row or not actor.strip() or (status == 'accepted' and row['status'] != 'verified') or (status != 'accepted' and row['status'] != 'inferred'):
        raise ValueError('Review industry relevance through the typed confirmation path.')
    conn.execute('UPDATE industry_project_impacts SET status = %s, reviewed_by = %s, reviewed_at = now(), review_reason = %s WHERE id = %s',
                 ({'accepted': 'verified', 'rejected': 'rejected', 'deferred': 'inferred'}[status], actor, reason, row['id']))
    create_decision(conn, org_id=str(row['org_id']), project_id=str(row['project_id']), actor=actor, rationale=reason,
                    decision_text=f"Industry relevance {status}: {row['description']}", evidence_refs=row['evidence_refs'],
                    linked_change_proposal_ids=[str(proposal['id'])])


def derive_findings(conn, org_id, relationships):
    live = {(i['industry_item_id'], i['project_id'], i['snapshot_key']) for i in observe(conn, org_id)}
    rows = conn.execute("SELECT * FROM industry_project_impacts WHERE org_id = %s AND status = 'verified'", (org_id,)).fetchall()
    rejected = {(str(r['industry_item_id']), str(r['project_id'])) for r in conn.execute(
        "SELECT industry_item_id, project_id FROM industry_project_impacts WHERE org_id = %s AND status = 'rejected'", (org_id,)).fetchall()}
    out = []
    for row in rows:
        if (str(row['industry_item_id']), str(row['project_id'])) in rejected:
            continue
        if (str(row['industry_item_id']), str(row['project_id']), row['snapshot_key']) not in live:
            continue
        for rel in relationships:
            if str(rel['source_project_id']) != str(row['project_id']):
                continue
            out.append(dict(finding_type='cross_project_impact', severity='medium',
                headline=f"Outside change may reach {rel['target_project_name']}",
                explanation=f"A reviewer confirmed relevance to {rel['source_project_name']}: {row['description']} "
                            f"Its confirmed {rel['relationship_type'].replace('_', ' ')} connection makes {rel['target_project_name']} a place to check. "
                            'Downstream impact remains an inference.',
                affected_project_ids=[str(row['project_id']), str(rel['target_project_id'])],
                evidence_refs=[{'kind': 'industry_impact', 'industry_impact_id': str(row['id'])},
                               {'kind': 'project_relationship', 'relationship_id': str(rel['id'])}] +
                              row['evidence_refs'] + list(rel['evidence_refs'] or []),
                confidence=min(float(row['confidence']), float(rel['confidence'])) if rel['confidence'] is not None else float(row['confidence']),
                suggested_action='Review the outside change with the connected project owner before changing its plan.'))
    return out
