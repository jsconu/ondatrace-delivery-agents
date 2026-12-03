import json

from tests.test_attention_streaming import findings
from tests.test_execution_graph import project


def test_leader_today_reports_complete_project_count_beyond_old_cutoff(client, pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Busy launch')
    findings(pg_conn, org_id, pid, 650)
    pg_conn.execute("UPDATE portfolio_findings SET finding_type = 'outcome_follow_up' WHERE org_id = %s", (org_id,))
    response = client.get(f'/orgs/{org_id}/today')
    assert response.status_code == 200
    assert '647 more on Busy launch' in response.text
    assert '650 things need you.' in response.text


def test_today_surfaces_late_customer_exposure_above_internal_noise(
    client, pg_conn, org_id
):
    """A leader should see the materially exposed item, not whichever rows happened to arrive first."""
    pid = project(pg_conn, org_id, 'Client launch')

    # Put enough high-severity internal work ahead of the customer item to cross a candidate page.
    internal = findings(pg_conn, org_id, pid, 80, severity='high')
    pg_conn.execute(
        "UPDATE portfolio_findings SET finding_type = 'shared_risk' WHERE id = ANY(%s::uuid[])",
        ([str(row['id']) for row in internal],),
    )

    pg_conn.execute(
        """INSERT INTO risk_register
           (project_id, risk_key, risk_description, category, severity, evidence, first_detected_date,
            still_open, customer_facing, lifecycle_status, last_observed_at)
           VALUES (%s, 'customer-commitment', 'Customer launch may miss commitment', 'schedule',
                   'medium', '[]', CURRENT_DATE, true, true, 'active', now())""",
        (pid,),
    )
    customer_id = str(pg_conn.execute(
        """INSERT INTO portfolio_findings
           (org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs)
           VALUES (%s, 'shared_risk', 'medium', 'Customer commitment at risk',
                   'A customer-facing launch commitment needs review.', %s::jsonb, %s::jsonb)
           RETURNING id""",
        (
            org_id,
            json.dumps([pid]),
            json.dumps([{'kind': 'risk', 'project_id': pid, 'key': 'customer-commitment'}]),
        ),
    ).fetchone()['id'])

    response = client.get(f'/orgs/{org_id}/today')
    assert response.status_code == 200
    html = response.text
    customer_href = f'/orgs/{org_id}/today/items/finding/{customer_id}'
    assert customer_href in html

    # Customer exposure should lift this medium item above every internal item that survives
    # the leader display limit. Equal-score internal rows have no guaranteed UUID/arrival tie order.
    internal_hrefs = [
        f"/orgs/{org_id}/today/items/finding/{row['id']}" for row in internal
    ]
    rendered_internal_positions = [html.index(href) for href in internal_hrefs if href in html]
    assert rendered_internal_positions
    assert html.index(customer_href) < min(rendered_internal_positions)

    detail = client.get(customer_href)
    assert detail.status_code == 200
    assert 'Why this priority?' not in detail.text   # the ranking orders Today; its reasons are not shown
