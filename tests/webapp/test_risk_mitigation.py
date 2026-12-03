from tests.test_execution_graph import project


def test_project_page_updates_risk_mitigation_without_resolving_risk(client, pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    rid = str(pg_conn.execute(
        """INSERT INTO risk_register
           (project_id, risk_key, risk_description, category, severity, first_detected_date, still_open)
           VALUES (%s, 'risk', 'Customer launch may slip', 'schedule', 'high', CURRENT_DATE, true)
           RETURNING id""",
        (pid,),
    ).fetchone()['id'])

    response = client.post(
        f'/orgs/{org_id}/projects/{pid}/risks/{rid}/mitigation',
        data={
            'mitigation_owner': 'Jordan',
            'mitigation_plan': 'Prepare fallback cutover',
            'mitigation_status': 'in_progress',
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    row = pg_conn.execute('SELECT * FROM risk_register WHERE id = %s', (rid,)).fetchone()
    assert row['still_open'] is True
    assert row['mitigation_owner'] == 'Jordan'
    assert row['mitigation_status'] == 'in_progress'

    page = client.get(f'/orgs/{org_id}/projects/{pid}')
    assert page.status_code == 200
    assert 'Prepare fallback cutover' in page.text
    assert 'In Progress' in page.text
