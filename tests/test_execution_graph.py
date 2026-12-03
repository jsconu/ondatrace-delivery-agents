"""Real PostgreSQL vertical slice: evidence -> inference -> review -> propagation."""
import json

import pytest

from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from pmo_agents.portfolio_intelligence.cross_project import derive_cross_project_findings, refresh_cross_project_findings
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_execution import accept_state_change_proposal, StaleProposalError, InvalidProposalError
from pmo_agents.state_change_proposals import review_state_change_proposal


def project(conn, org, name):
    return str(conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
                            (org, name)).fetchone()['id'])


def task(conn, project_id, title):
    return str(conn.execute("INSERT INTO tasks (project_id, title, status) VALUES (%s, %s, 'in_progress') RETURNING id",
                            (project_id, title)).fetchone()['id'])


def dependency(conn, org):
    a, b = project(conn, org, 'API'), project(conn, org, 'Launch')
    ta, tb = task(conn, a, 'API ready'), task(conn, b, 'Go live')
    d = conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s) RETURNING id",
                     (tb, ta)).fetchone()['id']
    return a, b, ta, tb, d


def risk(conn, project_id):
    conn.execute("INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
                 "first_detected_date, still_open) VALUES (%s, 'late', 'Delivery is late', 'schedule', 'high', CURRENT_DATE, true)",
                 (project_id,))


def proposal(conn, org):
    return conn.execute("SELECT * FROM state_change_proposals WHERE org_id = %s AND target_type = 'execution_relationship' "
                        "ORDER BY created_at, id", (org,)).fetchone()


def graph(conn, org):
    return conn.execute('SELECT * FROM execution_graph_relationships WHERE org_id = %s', (org,)).fetchone()


def test_discovery_is_reviewable_idempotent_and_never_verified(pg_conn, org_id, member_id):
    a, b, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    assert refresh_execution_graph(pg_conn, org_id) == 1
    first = graph(pg_conn, org_id)
    assert first['status'] == 'inferred' and first['confidence'] < 1
    assert first['evidence_refs'] and first['first_observed_at'] == first['last_observed_at']
    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert graph(pg_conn, org_id)['first_observed_at'] == first['first_observed_at']
    assert not pg_conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org_id,)).fetchone()
    assert derive_cross_project_findings(pg_conn, org_id) == []
    view = AttentionView(pg_conn, org_id, member_id, only_projects=[b])
    item, = view.queue()
    assert item['kind'] == 'possible_connection' and set(item['project_ids']) == {a, b}
    assert view.count() == 1
    detail = view.item('proposal', str(item['id']))
    assert detail['verification_status'] == 'inferred' and detail['last_observed_at']
    assert len(detail['projects']) == 2 and detail['evidence'][0]['text']


def test_confirmation_immediately_propagates_and_cannot_be_replayed(pg_conn, org_id):
    a, b, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    result = accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='reviewer@example.com')
    assert result['applied'] and len(result['relationship_ids']) == 1
    row = graph(pg_conn, org_id)
    assert row['status'] == 'verified' and row['reviewed_by'] == 'reviewer@example.com'
    findings = derive_cross_project_findings(pg_conn, org_id)
    assert len(findings) == 1 and findings[0]['affected_project_ids'] == [a, b]
    first = pg_conn.execute("SELECT * FROM portfolio_findings WHERE org_id = %s", (org_id,)).fetchone()
    refresh_cross_project_findings(pg_conn, org_id)
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s", (org_id,)).fetchone()['n'] == 1
    assert pg_conn.execute("SELECT first_observed_at FROM portfolio_findings WHERE id = %s", (first['id'],)).fetchone()['first_observed_at'] == first['first_observed_at']
    decision = pg_conn.execute("SELECT * FROM decision_records WHERE org_id = %s", (org_id,)).fetchone()
    assert decision['actor'] == 'reviewer@example.com' and decision['linked_change_proposal_ids'] == [str(p['id'])]
    with pytest.raises(ValueError):
        accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='second')


@pytest.mark.parametrize('status', ['rejected', 'deferred'])
def test_review_is_preserved_across_refreshes(pg_conn, org_id, status):
    dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    review_state_change_proposal(pg_conn, str(p['id']), status=status, reviewed_by='reviewer', review_reason='Not a delivery link')
    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert graph(pg_conn, org_id)['status'] == ('rejected' if status == 'rejected' else 'inferred')
    assert proposal(pg_conn, org_id)['status'] == status
    assert derive_cross_project_findings(pg_conn, org_id) == []


def test_rejection_suppresses_reproposal_after_cosmetic_source_change(pg_conn, org_id):
    _, _, ta, *_ = dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    review_state_change_proposal(pg_conn, str(proposal(pg_conn, org_id)['id']), status='rejected', reviewed_by='reviewer')
    pg_conn.execute("UPDATE tasks SET title = 'Renamed' WHERE id = %s", (ta,))
    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert pg_conn.execute('SELECT count(*) AS n FROM execution_graph_relationships WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1


def test_generic_review_cannot_promote_to_verified(pg_conn, org_id):
    dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    with pytest.raises(ValueError, match='typed acceptance'):
        review_state_change_proposal(pg_conn, str(proposal(pg_conn, org_id)['id']), status='accepted', reviewed_by='reviewer')
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    assert proposal(pg_conn, org_id)['status'] == 'open'


@pytest.mark.parametrize('change', ['remove', 'done', 'evidence'])
def test_stale_evidence_is_refused_without_partial_writes(pg_conn, org_id, change):
    _, _, ta, _, d = dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    if change == 'remove':
        pg_conn.execute('DELETE FROM task_dependencies WHERE id = %s', (d,))
    elif change == 'done':
        pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (ta,))
    else:
        pg_conn.execute("UPDATE tasks SET title = 'Changed evidence' WHERE id = %s", (ta,))
    with pytest.raises(StaleProposalError) as exc:
        accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='reviewer')
    if change == 'evidence':
        assert 'supporting evidence has changed' in str(exc.value)
    else:
        assert 'latest evidence no longer supports this connection' in str(exc.value)
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    assert proposal(pg_conn, org_id)['status'] == 'open'
    assert not pg_conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org_id,)).fetchone()
    created = refresh_execution_graph(pg_conn, org_id)
    assert created == (1 if change == 'evidence' else 0)
    old = pg_conn.execute('SELECT currently_observed FROM execution_graph_relationships WHERE id = %s', (p['target_id'],)).fetchone()
    assert old['currently_observed'] is False


def test_disappearing_support_preserves_verified_history_and_needs_recheck(pg_conn, org_id, member_id):
    a, _, _, _, d = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    refresh_execution_graph(pg_conn, org_id)
    accept_state_change_proposal(pg_conn, org_id, str(proposal(pg_conn, org_id)['id']), reviewed_by='reviewer')
    pg_conn.execute('DELETE FROM task_dependencies WHERE id = %s', (d,))
    assert derive_cross_project_findings(pg_conn, org_id) == []  # before the worker refreshes
    refresh_cross_project_findings(pg_conn, org_id)
    row = graph(pg_conn, org_id)
    assert row['status'] == 'verified' and not row['currently_observed']
    finding = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()
    assert finding['status'] == 'open' and finding['resolved_at'] is None and not finding['currently_supported']
    assert AttentionView(pg_conn, org_id, member_id).queue()[0]['why'].startswith('Needs recheck:')


def test_shared_active_allocations_propagate_in_both_directions_only_after_review(pg_conn, org_id):
    a, b = project(pg_conn, org_id, 'A'), project(pg_conn, org_id, 'B')
    for pid, name in ((a, 'Alex Smith'), (b, '  ALEX  smith ')):
        pg_conn.execute("INSERT INTO resource_allocations (project_id, person_name, hours_per_week, start_date) "
                        "VALUES (%s, %s, 10, CURRENT_DATE)", (pid, name))
        risk(pg_conn, pid)
    refresh_execution_graph(pg_conn, org_id)
    assert graph(pg_conn, org_id)['confidence'] < .9
    assert derive_cross_project_findings(pg_conn, org_id) == []
    accept_state_change_proposal(pg_conn, org_id, str(proposal(pg_conn, org_id)['id']), reviewed_by='reviewer')
    assert {tuple(f['affected_project_ids']) for f in derive_cross_project_findings(pg_conn, org_id)} == {(a, b), (b, a)}
    pg_conn.execute("UPDATE resource_allocations SET end_date = CURRENT_DATE - 1 WHERE project_id = %s", (a,))
    assert derive_cross_project_findings(pg_conn, org_id) == []


def test_tenant_boundaries_are_enforced_on_discovery_and_review(pg_conn, org_id):
    a, b, ta, tb, _ = dependency(pg_conn, org_id)
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    outside = task(pg_conn, project(pg_conn, other, 'Outside'), 'Secret')
    pg_conn.execute('INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)', (ta, outside))
    assert refresh_execution_graph(pg_conn, org_id) == 1
    assert refresh_execution_graph(pg_conn, other) == 0
    with pytest.raises(ValueError):
        accept_state_change_proposal(pg_conn, other, str(proposal(pg_conn, org_id)['id']), reviewed_by='outsider')
    with pytest.raises(Exception), pg_conn.transaction():
        pg_conn.execute("INSERT INTO execution_graph_relationships (org_id, source_project_id, target_project_id, relationship_type, "
                        "identity_key, inference_key, description, evidence_refs, confidence) "
                        "VALUES (%s, %s, %s, 'dependency', 'bad', 'bad', 'bad', '[{}]', .9)", (other, a, b))


def test_personal_task_source_stays_private_through_confirmation(pg_conn, org_id, member_id):
    a, _, ta, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('private@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)', (owner, org_id))
    message = pg_conn.execute("INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
                              "VALUES (%s, 'gmail', 'Private', 'Secret context', true, %s) RETURNING id", (org_id, owner)).fetchone()['id']
    pg_conn.execute("INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id, url) "
                    "VALUES (%s, 'gmail', 'email', 'Private context', %s, 'https://example.com/source')", (ta, message))
    refresh_execution_graph(pg_conn, org_id)
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    view = AttentionView(pg_conn, org_id, owner)
    assert view.count() == 1
    p = proposal(pg_conn, org_id)
    assert any(e.get('url') == 'https://example.com/source' for e in view.item('proposal', str(p['id']))['evidence'])
    accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='private@example.com')
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    assert view.queue()[0]['only_you'] is True


def test_a_connection_its_owner_confirms_reaches_the_organization_without_the_source(pg_conn, org_id, member_id):
    """Decided 2026-10-12: a PM's own sources stay theirs; the connection they confirm is project knowledge."""
    a, _, ta, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('pm@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)', (owner, org_id))
    message = str(pg_conn.execute("INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
                                  "VALUES (%s, 'gmail', 'Private', 'Secret context', true, %s) RETURNING id",
                                  (org_id, owner)).fetchone()['id'])
    pg_conn.execute("INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id) "
                    "VALUES (%s, 'gmail', 'email', 'Private context', %s)", (ta, message))
    refresh_execution_graph(pg_conn, org_id)
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    p = proposal(pg_conn, org_id)
    accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='pm@example.com', accepted_by_user_id=owner)

    confirmed = pg_conn.execute('SELECT evidence_refs FROM project_relationships WHERE org_id = %s', (org_id,)).fetchone()
    assert message not in json.dumps(confirmed['evidence_refs']) and 'Private context' not in json.dumps(confirmed['evidence_refs'])
    assert {'kind': 'accepted_from_own_sources', 'accepted_by': owner, 'proposal_id': str(p['id'])} in confirmed['evidence_refs']
    # The member now sees the cross-project consequence, and nothing from the email.
    item, = AttentionView(pg_conn, org_id, member_id).queue()
    assert item['kind'] != 'possible_connection'
    assert 'Secret context' not in json.dumps(item, default=str) and 'Private context' not in json.dumps(item, default=str)
    decision = pg_conn.execute("SELECT evidence_refs FROM decision_records WHERE org_id = %s "
                               "AND decision_text LIKE 'Connection accepted%%'", (org_id,)).fetchone()
    assert message not in json.dumps(decision['evidence_refs'])


def test_deleted_personal_source_cannot_reappear_as_public_evidence(pg_conn, org_id, member_id):
    _, _, ta, *_ = dependency(pg_conn, org_id)
    pg_conn.execute("INSERT INTO task_sources (task_id, source, source_key, label) "
                    "VALUES (%s, 'gmail', 'deleted-email', 'Sensitive sender')", (ta,))
    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert AttentionView(pg_conn, org_id, member_id).count() == 0


def test_evidence_revision_needs_new_confirmation_and_old_version_cannot_bypass_rejection(pg_conn, org_id, member_id):
    a, _, ta, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    refresh_execution_graph(pg_conn, org_id)
    original = proposal(pg_conn, org_id)
    pg_conn.execute("UPDATE tasks SET title = 'Revised task' WHERE id = %s", (ta,))
    assert refresh_execution_graph(pg_conn, org_id) == 1
    revision = pg_conn.execute("SELECT * FROM state_change_proposals WHERE org_id = %s AND id <> %s", (org_id, original['id'])).fetchone()
    assert AttentionView(pg_conn, org_id, member_id).count() == 1
    review_state_change_proposal(pg_conn, str(revision['id']), status='rejected', reviewed_by='reviewer')
    pg_conn.execute("UPDATE tasks SET title = 'API ready' WHERE id = %s", (ta,))
    refresh_execution_graph(pg_conn, org_id)
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    with pytest.raises(InvalidProposalError):
        accept_state_change_proposal(pg_conn, org_id, str(original['id']), reviewed_by='reviewer')


def test_failure_recording_decision_rolls_back_confirmation(pg_conn, org_id, monkeypatch):
    dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    def fail(*args, **kwargs):
        raise RuntimeError('audit write failed')
    monkeypatch.setattr('pmo_agents.portfolio_intelligence.execution_graph.create_decision', fail)
    with pytest.raises(RuntimeError):
        accept_state_change_proposal(pg_conn, org_id, str(p['id']), reviewed_by='reviewer')
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    assert proposal(pg_conn, org_id)['status'] == 'open'
    assert not pg_conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org_id,)).fetchone()



def test_multiple_task_dependencies_create_one_connection_proposal(pg_conn, org_id, member_id):
    a, b = project(pg_conn, org_id, 'API'), project(pg_conn, org_id, 'Launch')
    for source_title, target_title in [('API ready', 'Go live'), ('Security approved', 'Production cutover')]:
        source = task(pg_conn, a, source_title)
        target = task(pg_conn, b, target_title)
        pg_conn.execute(
            'INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)',
            (target, source),
        )

    assert refresh_execution_graph(pg_conn, org_id) == 1
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM state_change_proposals WHERE org_id = %s AND target_type = 'execution_relationship'",
        (org_id,),
    ).fetchone()['n'] == 1
    row = graph(pg_conn, org_id)
    refs = [r for r in row['evidence_refs'] if r.get('kind') == 'task_dependency']
    assert len(refs) == 2
    assert AttentionView(pg_conn, org_id, member_id).count() == 1



def test_bundled_dependency_inherits_private_evidence_from_every_edge(pg_conn, org_id, member_id):
    a, b = project(pg_conn, org_id, 'API'), project(pg_conn, org_id, 'Launch')
    source_one, target_one = task(pg_conn, a, 'API ready'), task(pg_conn, b, 'Go live')
    source_two, target_two = task(pg_conn, a, 'Security approved'), task(pg_conn, b, 'Production cutover')
    pg_conn.execute(
        'INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s), (%s, %s)',
        (target_one, source_one, target_two, source_two),
    )

    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('bundle-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)', (owner, org_id))
    message = pg_conn.execute(
        """INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id)
           VALUES (%s, 'gmail', 'Private', 'Sensitive second dependency', true, %s) RETURNING id""",
        (org_id, owner),
    ).fetchone()['id']
    pg_conn.execute(
        """INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id, url)
           VALUES (%s, 'gmail', 'private-second-edge', 'Sensitive second dependency', %s,
                   'https://example.com/private-second')""",
        (source_two, message),
    )

    assert refresh_execution_graph(pg_conn, org_id) == 1
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    owner_view = AttentionView(pg_conn, org_id, owner)
    assert owner_view.count() == 1
    row = graph(pg_conn, org_id)
    assert any(ref.get('message_id') == str(message) for ref in row['evidence_refs'])
    assert any(ref.get('url') == 'https://example.com/private-second' for ref in row['evidence_refs'])


def test_orphaned_personal_source_on_any_bundled_dependency_suppresses_connection(pg_conn, org_id, member_id):
    a, b = project(pg_conn, org_id, 'API'), project(pg_conn, org_id, 'Launch')
    source_one, target_one = task(pg_conn, a, 'API ready'), task(pg_conn, b, 'Go live')
    source_two, target_two = task(pg_conn, a, 'Security approved'), task(pg_conn, b, 'Production cutover')
    pg_conn.execute(
        'INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s), (%s, %s)',
        (target_one, source_one, target_two, source_two),
    )
    pg_conn.execute(
        """INSERT INTO task_sources (task_id, source, source_key, label)
           VALUES (%s, 'gmail', 'deleted-private-second-edge', 'Sensitive deleted sender')""",
        (source_two,),
    )

    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert AttentionView(pg_conn, org_id, member_id).count() == 0


def _confirm(conn, org):
    refresh_execution_graph(conn, org)
    accept_state_change_proposal(conn, org, str(proposal(conn, org)['id']), reviewed_by='reviewer')


def _message(conn, org, source, personal=False):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal) VALUES (%s, %s, 'someone', 'x', %s) "
        "RETURNING id", (org, source, personal)).fetchone()['id'])


def _open_link_reviews(conn, org):
    return conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id = %s "
                        "AND target_type = 'execution_relationship' AND status = 'open'", (org,)).fetchone()['n']


def test_shared_evidence_added_to_a_confirmed_link_keeps_it_confirmed(pg_conn, org_id):
    """Approving a Teams-backed date change attaches that message to the upstream task. The link the
    downstream PM confirmed must keep carrying decisions, without asking anyone to confirm it again."""
    from pmo_agents.portfolio_intelligence.cross_project import fetch_active_relationships
    from pmo_agents.schedule.sources import record_task_source
    _, _, ta, *_ = dependency(pg_conn, org_id)
    _confirm(pg_conn, org_id)
    record_task_source(pg_conn, ta, 'teams_signal', 'Sprint channel',
                       inbox_message_id=_message(pg_conn, org_id, 'teams_signal'))
    assert len(fetch_active_relationships(pg_conn, org_id)) == 1
    assert refresh_execution_graph(pg_conn, org_id) == 0
    assert _open_link_reviews(pg_conn, org_id) == 0


@pytest.mark.parametrize('kind', ['personal_message', 'email_source', 'changed_confirmed_evidence'])
def test_other_evidence_changes_still_need_a_fresh_review(pg_conn, org_id, kind):
    from pmo_agents.portfolio_intelligence.cross_project import fetch_active_relationships
    from pmo_agents.schedule.sources import record_task_source
    _, _, ta, *_ = dependency(pg_conn, org_id)
    _confirm(pg_conn, org_id)
    if kind == 'personal_message':
        record_task_source(pg_conn, ta, 'teams_signal', 'A private chat',
                           inbox_message_id=_message(pg_conn, org_id, 'teams_signal', personal=True))
    elif kind == 'email_source':
        record_task_source(pg_conn, ta, 'outlook_email', 'Someone\'s inbox',
                           inbox_message_id=_message(pg_conn, org_id, 'outlook_email'))
    else:
        pg_conn.execute("UPDATE tasks SET title = 'Revised task' WHERE id = %s", (ta,))
    assert fetch_active_relationships(pg_conn, org_id) == []
    assert refresh_execution_graph(pg_conn, org_id) == 1
