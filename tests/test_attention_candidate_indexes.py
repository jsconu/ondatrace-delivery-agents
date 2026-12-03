from tests.test_execution_graph import project


INDEXES = {
    "portfolio_findings_open_attention_order_idx",
    "portfolio_findings_open_projects_gin_idx",
    "state_change_proposals_open_attention_order_idx",
    "decision_records_attention_order_idx",
    "execution_graph_identity_status_idx",
    "execution_graph_current_target_idx",
}


def _index_defs(conn):
    rows = conn.execute(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND indexname = ANY(%s::text[])",
        (sorted(INDEXES),),
    ).fetchall()
    return {row["indexname"]: row["indexdef"] for row in rows}


def test_attention_candidate_indexes_keep_live_state_in_the_predicate(pg_conn):
    definitions = _index_defs(pg_conn)
    assert set(definitions) == INDEXES

    finding = definitions["portfolio_findings_open_attention_order_idx"]
    assert "WHERE (status = 'open'::text)" in finding
    assert "CASE severity" in finding
    assert "decision_needed DESC" in finding
    assert "last_observed_at DESC" in finding

    project_scope = definitions["portfolio_findings_open_projects_gin_idx"]
    assert "USING gin (affected_project_ids)" in project_scope
    assert "WHERE (status = 'open'::text)" in project_scope

    proposal = definitions["state_change_proposals_open_attention_order_idx"]
    assert "(org_id, created_at, id)" in proposal
    assert "WHERE (status = 'open'::text)" in proposal

    decision = definitions["decision_records_attention_order_idx"]
    assert "(org_id, created_at DESC, id)" in decision
    assert "status = 'proposed'::text" in decision
    assert "outcome_status = ANY" in decision

    graph_identity = definitions["execution_graph_identity_status_idx"]
    assert "(org_id, identity_key, status)" in graph_identity

    graph_target = definitions["execution_graph_current_target_idx"]
    assert "(org_id, target_project_id, id)" in graph_target
    assert "WHERE currently_observed" in graph_target


def test_open_finding_order_can_use_matching_expression_index(pg_conn, org_id):
    pid = project(pg_conn, org_id, "Indexed queue")
    pg_conn.execute(
        "INSERT INTO portfolio_findings "
        "(org_id, finding_type, severity, headline, explanation, affected_project_ids, decision_needed) "
        "SELECT %s, 'shared_risk', "
        "CASE i %% 4 WHEN 0 THEN 'critical' WHEN 1 THEN 'high' WHEN 2 THEN 'medium' ELSE 'low' END, "
        "'Finding ' || i, 'Evidence', to_jsonb(ARRAY[%s::text]), i %% 2 = 0 "
        "FROM generate_series(1, 1000) AS i",
        (org_id, pid),
    )
    pg_conn.execute("ANALYZE portfolio_findings")

    with pg_conn.transaction():
        pg_conn.execute("SET LOCAL enable_seqscan = off")
        rows = pg_conn.execute(
            "EXPLAIN (COSTS OFF) "
            "SELECT id FROM portfolio_findings "
            "WHERE org_id = %s AND status = 'open' "
            "ORDER BY CASE severity "
            "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, "
            "decision_needed DESC, last_observed_at DESC, id LIMIT 50",
            (org_id,),
        ).fetchall()

    plan = "\n".join(row["QUERY PLAN"] for row in rows)
    assert "portfolio_findings_open_attention_order_idx" in plan
    assert "Sort" not in plan
