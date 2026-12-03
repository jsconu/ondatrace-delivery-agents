"""Browser walkthrough of existing graph behavior using synthetic, isolated project evidence.

Run only against a migrated local *_test database. No auth overrides, provider calls, workers or LLMs.
Artifacts include actual rendered screens and a trace for diagnosis; they contain sample data only.
"""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.request import urlopen
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from playwright.sync_api import expect, sync_playwright

from pmo_agents.schedule.sources import record_task_source
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

OUT = Path('artifacts/execution-graph')
BASE = 'http://127.0.0.1:8765'
_client_addresses = itertools.count(1)


def new_context(browser, **options):
    """A browser session with its own client address. The login rate limit (10 per address per
    5 minutes) counts in the shared test database, so if every scenario logged in from 127.0.0.1
    this script and the next walkthrough would soon hit it."""
    headers = {'X-Forwarded-For': f'198.51.100.{next(_client_addresses)}'}
    return browser.new_context(extra_http_headers=headers, **options)


def seed(conn, scenario, password):
    suffix = uuid4().hex[:10]
    org = str(conn.execute("INSERT INTO orgs (name, is_pilot, automation_enabled) "
                          "VALUES (%s, true, false) RETURNING id",
                          (f'Sample launch — {scenario}',)).fetchone()['id'])
    users = []
    for name, owner in [('reviewer', False), ('other-owner', True)]:
        email = f'{name}-{suffix}@example.test'
        uid = str(conn.execute('INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id',
                               (email, hash_password(password))).fetchone()['id'])
        conn.execute('INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, %s)', (org, uid, owner))
        conn.execute('INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)', (uid, TERMS_VERSION))
        users.append((uid, email))
    projects, tasks = [], []
    for name, task in [('Identity API', 'Publish authentication endpoint'),
                       ('Customer Launch', 'Enable customer sign-in')]:
        pid = str(conn.execute("INSERT INTO projects (org_id, project_name, status) "
                               "VALUES (%s, %s, 'finalized') RETURNING id", (org, name)).fetchone()['id'])
        tid = str(conn.execute("INSERT INTO tasks (project_id, title, status) "
                               "VALUES (%s, %s, 'in_progress') RETURNING id", (pid, task)).fetchone()['id'])
        projects.append(pid)
        tasks.append(tid)
    dep = str(conn.execute('INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s) RETURNING id',
                           (tasks[1], tasks[0])).fetchone()['id'])
    personal = scenario in ('private', 'revoked')
    message = str(conn.execute(
        'INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) '
        'VALUES (%s, %s, %s, %s, %s, %s) RETURNING id',
        (org, 'gmail' if personal else 'manual', 'Sample engineering lead',
         'Customer sign-in needs the authentication endpoint. Security review is still pending.',
         personal, users[0][0] if personal else None)).fetchone()['id'])
    record_task_source(conn, tasks[0], 'gmail' if personal else 'manual',
                       'Sample engineering update', inbox_message_id=message, fields=['title'])
    conn.execute("INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
                 "suggested_action, first_detected_date, still_open) VALUES (%s, 'security-review', %s, "
                 "'schedule', 'high', %s, CURRENT_DATE, true)",
                 (projects[0], 'Authentication endpoint may be late because security review is pending.',
                  'Ask the API owner when security review can finish, then check the launch sequence with the launch owner.'))
    return dict(org=org, users=users, projects=projects, dependency=dep, tasks=tasks)


def login(page, email, password, org):
    page.goto(BASE + '/login')
    page.get_by_label('Email', exact=True).fill(email)
    page.get_by_label('Password', exact=True).fill(password)
    page.get_by_role('button', name='Log in', exact=True).click()
    # First login intentionally lands on /onboarding/role before an org is selected. Returning
    # users with a saved role go straight to their single org's Today page. Those are the only two
    # states this graph walkthrough should tolerate.
    page.wait_for_load_state('networkidle')
    if '/onboarding/role' in page.url:
        skip = page.get_by_role('button', name='Skip for now', exact=True)
        expect(skip).to_be_visible()
        skip.click()
    elif f'/orgs/{org}/today' not in page.url:
        body = page.locator('body').inner_text()[:500]
        raise AssertionError(f'Unexpected post-login destination {page.url}: {body}')
    page.wait_for_url(f'**/orgs/{org}/today')


def submit(page, button):
    """Click a form's button and wait for the page it leads to. Waiting for network idle after the
    click could pass before the post even started, so a check right after it raced the reload
    (the shared-resource step's flaky "Needs recheck:" count)."""
    with page.expect_navigation():
        page.get_by_role('button', name=button, exact=True).click()
    page.wait_for_load_state('networkidle')


def capture(page, name):
    page.screenshot(path=str(OUT / f'{name}.png'), full_page=True)
    # Rendered HTML helps review text/accessibility without inferring it from pixels.
    (OUT / f'{name}.txt').write_text(page.locator('body').inner_text(), encoding='utf-8')


def proposal(conn, org):
    return conn.execute("SELECT p.id, g.status, g.currently_observed FROM state_change_proposals p "
                        "JOIN execution_graph_relationships g ON g.id = p.target_id::uuid "
                        "WHERE p.org_id = %s AND p.target_type = 'execution_relationship' "
                        "ORDER BY p.created_at DESC, p.id DESC LIMIT 1", (org,)).fetchone()


def exercise(browser, conn, scenario, password, results):
    data = seed(conn, scenario, password)
    org = data['org']
    context = new_context(browser, viewport={'width': 1365, 'height': 1000})
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()
    try:
        login(page, data['users'][0][1], password, org)
        submit(page, 'Check for updates')
        p = proposal(conn, org)
        assert p and p['status'] == 'inferred'
        assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
        assert not conn.execute("SELECT 1 FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact'", (org,)).fetchone()
        capture(page, f'{scenario}-01-discovered')
        detail = f"/orgs/{org}/today/items/proposal/{p['id']}"
        page.locator(f'a.card-title-link[href="{detail}"]').first.click()
        expect(page.get_by_role('button', name='Confirm relationship', exact=True)).to_be_visible()
        expect(page.get_by_text('does not change any task, date, or source record', exact=False)).to_be_visible()
        page.locator('details').filter(has=page.locator('#evidence-heading')).locator('summary').click()
        expect(page.get_by_text('Publish authentication endpoint', exact=False).first).to_be_visible()
        expect(page.locator('.ev-reference')).to_have_text('Source reference: Sample engineering update')
        expect(page.locator('blockquote')).to_have_count(0)
        capture(page, f'{scenario}-02-evidence')

        if scenario == 'stale':
            conn.execute('DELETE FROM task_dependencies WHERE id = %s', (data['dependency'],))
            submit(page, 'Confirm relationship')
            assert 'error=' in page.url
            assert proposal(conn, org)['status'] == 'inferred'
            assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
            expect(page.get_by_text('latest evidence no longer supports this connection', exact=False)).to_be_visible()
            expect(page.get_by_text('Choose Check for updates to refresh the evidence', exact=False)).to_be_visible()
            capture(page, 'stale-03-refused')
            submit(page, 'Check for updates')
            expect(page.locator(f'a[href="{detail}"]')).to_have_count(0)
            assert not proposal(conn, org)['currently_observed']
            assert page.goto(BASE + detail).status == 200
            expect(page.get_by_role('button', name='Confirm relationship', exact=True)).to_have_count(0)
            expect(page.get_by_role('button', name='Check for updates', exact=True)).to_be_visible()
            capture(page, 'stale-04-history-after-refresh')
        elif scenario == 'changed':
            # The relationship still exists, but its supporting source description changed after
            # the reviewer opened the card. The old proposal must not silently inherit that evidence.
            conn.execute(
                'UPDATE task_sources SET label = %s WHERE task_id = %s',
                ('Revised engineering update after security review', data['tasks'][0]),
            )
            old_proposal_id = str(p['id'])
            submit(page, 'Confirm relationship')
            assert 'error=' in page.url
            assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
            expect(page.get_by_text('supporting evidence has changed', exact=False)).to_be_visible()
            capture(page, 'changed-03-old-review-refused')

            # A scan creates a fresh review tied to the new evidence version. This is deliberately
            # a new proposal rather than mutating the evidence under the reviewer's prior decision.
            page.goto(BASE + f'/orgs/{org}/today')
            submit(page, 'Check for updates')
            fresh = proposal(conn, org)
            assert fresh and str(fresh['id']) != old_proposal_id and fresh['status'] == 'inferred'
            fresh_detail = f"/orgs/{org}/today/items/proposal/{fresh['id']}"
            expect(page.locator(f'a[href="{detail}"]')).to_have_count(0)
            expect(page.locator(f'a.card-title-link[href="{fresh_detail}"]').first).to_be_visible()
            capture(page, 'changed-04-fresh-review-queue')
            page.goto(BASE + detail)
            expect(page.get_by_role('button', name='Confirm relationship', exact=True)).to_have_count(0)
            expect(page.get_by_role('button', name='Check for updates', exact=True)).to_be_visible()
            page.goto(BASE + f'/orgs/{org}/today')
            page.locator(f'a.card-title-link[href="{fresh_detail}"]').first.click()
            page.locator('details').filter(has=page.locator('#evidence-heading')).locator('summary').click()
            expect(page.locator('.ev-reference')).to_have_text('Source reference: Revised engineering update after security review')
            expect(page.get_by_role('button', name='Confirm relationship', exact=True)).to_be_visible()
            capture(page, 'changed-05-fresh-review-evidence')
        elif scenario == 'revoked':
            # The reviewer could see this personal Gmail evidence when the page was opened. If
            # access changes before they submit, the POST must re-check visibility and refuse it.
            conn.execute(
                'UPDATE inbox_messages SET owner_user_id = %s WHERE id = ('
                'SELECT inbox_message_id FROM task_sources WHERE task_id = %s AND inbox_message_id IS NOT NULL LIMIT 1)',
                (data['users'][1][0], data['tasks'][0]),
            )
            submit(page, 'Confirm relationship')
            assert 'error=' in page.url
            assert proposal(conn, org)['status'] == 'inferred'
            assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
            expect(page.get_by_text("That item isn't available any more", exact=False)).to_be_visible()
            expect(page.locator(f'a[href="{detail}"]')).to_have_count(0)
            capture(page, 'revoked-03-action-refused')
        elif scenario == 'reject':
            page.get_by_role('button', name='Keep separate', exact=True).click()
            # A later wording/provenance revision for the same underlying connection must respect
            # the human's "keep separate" decision instead of resurfacing a fresh proposal.
            conn.execute(
                'UPDATE task_sources SET label = %s WHERE task_id = %s',
                ('Reworded engineering dependency evidence', data['tasks'][0]),
            )
            submit(page, 'Check for updates')
            assert proposal(conn, org)['status'] == 'rejected'
            count = conn.execute(
                "SELECT count(*) AS n FROM state_change_proposals "
                "WHERE org_id = %s AND target_type = 'execution_relationship'",
                (org,),
            ).fetchone()['n']
            assert count == 1
            expect(page.locator(f'a[href="{detail}"]')).to_have_count(0)
            assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
            capture(page, 'reject-03-stays-rejected-after-evidence-change')
        else:
            submit(page, 'Confirm relationship')
            assert proposal(conn, org)['status'] == 'verified'
            finding = conn.execute("SELECT * FROM portfolio_findings WHERE org_id = %s "
                                   "AND finding_type = 'cross_project_impact'", (org,)).fetchone()
            assert finding and finding['currently_supported']
            page.get_by_role('link', name='Identity API may affect Customer Launch', exact=True).first.click()
            expect(page.get_by_text('Ask the API owner when security review can finish', exact=False).first).to_be_visible()
            expect(page.get_by_text('knock-on effect is still an inference', exact=False)).to_be_visible()
            expect(page.get_by_text("does not change either project's plan", exact=False)).to_be_visible()
            capture(page, f'{scenario}-03-downstream-warning')
            if scenario == 'private':
                # Decided 2026-10-12: a connection confirmed from the confirmer's own email is project
                # knowledge, so the other owner sees the knock-on finding -- but never the email's text,
                # sender or label, and never the suggestion that rested on it.
                private_text = ('Customer sign-in needs the authentication endpoint', 'Sample engineering lead',
                                'Sample engineering update')
                other = new_context(browser)
                try:
                    outsider = other.new_page()
                    login(outsider, data['users'][1][1], password, org)
                    expect(outsider.get_by_text('Identity API may affect Customer Launch', exact=True).first).to_be_visible()
                    assert not any(text in outsider.content() for text in private_text)
                    capture(outsider, 'private-04-other-owner-today')
                    assert outsider.goto(BASE + f"/orgs/{org}/today/items/finding/{finding['id']}").status == 200
                    html = outsider.content()
                    assert 'from their own email, calendar or meetings' in html
                    assert not any(text in html for text in private_text)
                    capture(outsider, 'private-05-other-owner-finding')
                    assert outsider.goto(BASE + detail).status == 404
                finally:
                    other.close()
            else:
                conn.execute('DELETE FROM task_dependencies WHERE id = %s', (data['dependency'],))
                page.goto(BASE + f'/orgs/{org}/today')
                submit(page, 'Check for updates')
                historical = conn.execute('SELECT * FROM portfolio_findings WHERE id = %s', (finding['id'],)).fetchone()
                assert historical and not historical['currently_supported'] and historical['status'] == 'open'
                capture(page, 'confirm-04-support-removed')
        results.append({'scenario': scenario, 'passed': True})
    except Exception:
        capture(page, f'{scenario}-FAILED')
        results.append({'scenario': scenario, 'passed': False})
        raise
    finally:
        context.tracing.stop(path=str(OUT / f'{scenario}-trace.zip'))
        context.close()


def exercise_shared_resource(browser, conn, password, results):
    """A shared name needs review; active allocations do not prove overload."""
    scenario = 'shared-resource'
    data = seed(conn, scenario, password)
    org = data['org']
    conn.execute('DELETE FROM task_dependencies WHERE id = %s', (data['dependency'],))
    for project_id, person in zip(data['projects'], ('Sam Rivera', '  SAM  RIVERA ')):
        conn.execute(
            'INSERT INTO resource_allocations (project_id, person_name, hours_per_week, start_date) '
            'VALUES (%s, %s, 10, CURRENT_DATE - 7)', (project_id, person),
        )
    conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "suggested_action, first_detected_date, still_open) VALUES (%s, 'launch-review', "
        "'Launch readiness review may need more time.', 'schedule', 'high', "
        "'Ask the launch owner about the review schedule.', CURRENT_DATE, true)",
        (data['projects'][1],),
    )
    context = new_context(browser, viewport={'width': 1365, 'height': 1000})
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()
    try:
        login(page, data['users'][0][1], password, org)
        submit(page, 'Check for updates')
        p = proposal(conn, org)
        assert p and p['status'] == 'inferred'
        assert not conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org,)).fetchone()
        assert not conn.execute('SELECT 1 FROM portfolio_findings WHERE org_id = %s', (org,)).fetchone()
        detail = f"/orgs/{org}/today/items/proposal/{p['id']}"
        page.locator(f'a.card-title-link[href="{detail}"]').first.click()
        expect(page.locator('.item-lede')).to_contain_text('have active allocations')
        page.locator('details').filter(has=page.locator('#evidence-heading')).locator('summary').click()
        evidence = page.locator('.ev-text')
        expect(evidence.filter(has_text='Identity API:')).to_contain_text('10')
        expect(evidence.filter(has_text='Customer Launch:')).to_contain_text('10')
        page.get_by_text('How these were connected', exact=True).click()
        expect(page.get_by_text('Matching names may belong to different people.', exact=True)).to_be_visible()
        expect(page.get_by_text('Shared allocations alone do not establish overload or a scheduling conflict.', exact=True)).to_be_visible()
        capture(page, 'shared-resource-01-evidence-and-assumptions')

        submit(page, 'Confirm relationship')
        assert proposal(conn, org)['status'] == 'verified'
        links = conn.execute(
            "SELECT source_project_id::text, target_project_id::text FROM project_relationships "
            "WHERE org_id = %s AND relationship_type = 'shared_resource'", (org,),
        ).fetchall()
        a, b = data['projects']
        assert {(r['source_project_id'], r['target_project_id']) for r in links} == {(a, b), (b, a)}
        for title in ('Identity API may affect Customer Launch', 'Customer Launch may affect Identity API'):
            expect(page.get_by_role('link', name=title, exact=True).first).to_be_visible()
        findings = conn.execute(
            "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact'",
            (org,),
        ).fetchall()
        assert len(findings) == 2
        capture(page, 'shared-resource-02-confirmed-both-directions')

        conn.execute('UPDATE resource_allocations SET end_date = CURRENT_DATE - 1 WHERE project_id = %s', (a,))
        submit(page, 'Check for updates')
        historical = conn.execute(
            'SELECT id, status, currently_supported FROM portfolio_findings WHERE org_id = %s', (org,),
        ).fetchall()
        assert {r['id'] for r in historical} == {r['id'] for r in findings}
        assert all(r['status'] == 'open' and not r['currently_supported'] for r in historical)
        expect(page.get_by_text('Needs recheck:', exact=False)).to_have_count(2)
        capture(page, 'shared-resource-03-expired-support')
        results.append({'scenario': scenario, 'passed': True})
    except Exception:
        capture(page, f'{scenario}-FAILED')
        results.append({'scenario': scenario, 'passed': False})
        raise
    finally:
        context.tracing.stop(path=str(OUT / f'{scenario}-trace.zip'))
        context.close()


def main():
    dsn = os.environ['DATABASE_URL']
    options = conninfo_to_dict(dsn)
    if not options.get('dbname', '').endswith('_test') or options.get('host') not in ('localhost', '127.0.0.1'):
        raise SystemExit('Walkthrough requires a local *_test database.')
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    password = secrets.token_urlsafe(24)
    with (OUT / 'server.log').open('w') as log:
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'webapp.main:app',
                                   '--host', '127.0.0.1', '--port', '8765'], stdout=log, stderr=log)
        try:
            for _ in range(60):
                try:
                    with urlopen(BASE + '/login', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError('Web app failed to start; inspect server.log')
                    time.sleep(.5)
            else:
                raise RuntimeError('Web app startup timed out')
            with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn, sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    for scenario in ('confirm', 'reject', 'stale', 'changed', 'revoked', 'private'):
                        exercise(browser, conn, scenario, password, results)
                    exercise_shared_resource(browser, conn, password, results)
                finally:
                    browser.close()
        finally:
            (OUT / 'results.json').write_text(json.dumps(results, indent=2))
            server.terminate()
            server.wait(timeout=10)
    print(json.dumps(results))


if __name__ == '__main__':
    main()
