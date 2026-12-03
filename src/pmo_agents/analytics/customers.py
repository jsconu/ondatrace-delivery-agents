"""Read-only account metadata for the site Operator directory.

Keep project content and source-derived memory outside these queries.
"""

PAGE_SIZE = 50


def _search_pattern(query: str) -> str:
    # Search is literal, including %, _ and backslashes supplied by the operator.
    return "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_customers(conn, *, query: str = "", page: int = 1) -> dict:
    pattern = _search_pattern(query)
    where = """u.email ILIKE %(pattern)s OR u.id::text ILIKE %(pattern)s
        OR EXISTS (
            SELECT 1 FROM user_orgs membership JOIN orgs o ON o.id = membership.org_id
            WHERE membership.user_id = u.id AND o.name ILIKE %(pattern)s
        )"""
    params = {"pattern": pattern, "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}
    total = conn.execute(
        f"SELECT count(*) AS total FROM users u WHERE {where}", params,
    ).fetchone()["total"]
    rows = conn.execute(
        f"""SELECT u.id, u.email, u.created_at,
                   (SELECT count(*) FROM user_orgs m WHERE m.user_id = u.id) AS team_count
            FROM users u WHERE {where}
            ORDER BY lower(u.email), u.id LIMIT %(limit)s OFFSET %(offset)s""",
        params,
    ).fetchall()
    return {"rows": rows, "total": total}


def list_accounts(conn, *, query: str = "", page: int = 1) -> dict:
    pattern = _search_pattern(query)
    where = """o.name ILIKE %(pattern)s OR o.id::text ILIKE %(pattern)s
        OR o.stripe_customer_id ILIKE %(pattern)s
        OR EXISTS (
            SELECT 1 FROM user_orgs m JOIN users u ON u.id = m.user_id
            WHERE m.org_id = o.id AND u.email ILIKE %(pattern)s
        )"""
    params = {"pattern": pattern, "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}
    total = conn.execute(
        f"SELECT count(*) AS total FROM orgs o WHERE {where}", params,
    ).fetchone()["total"]
    rows = conn.execute(
        f"""SELECT o.id, o.name, o.is_pilot, o.billing_exempt,
                   (o.stripe_customer_id IS NOT NULL) AS has_billing,
                   (SELECT count(*) FROM user_orgs m WHERE m.org_id = o.id) AS member_count
            FROM orgs o WHERE {where}
            ORDER BY lower(o.name), o.id LIMIT %(limit)s OFFSET %(offset)s""",
        params,
    ).fetchall()
    return {"rows": rows, "total": total}


def customer_detail(conn, user_id) -> dict | None:
    person = conn.execute(
        "SELECT id, email, created_at FROM users WHERE id = %s", (user_id,),
    ).fetchone()
    if person is None:
        return None
    memberships = conn.execute(
        """SELECT o.id, o.name, m.is_owner, m.is_admin, m.created_at
           FROM user_orgs m JOIN orgs o ON o.id = m.org_id
           WHERE m.user_id = %s ORDER BY lower(o.name), o.id""", (user_id,),
    ).fetchall()
    return {"person": person, "memberships": memberships}


def account_detail(conn, org_id) -> dict | None:
    account = conn.execute(
        """SELECT id, name, created_at, is_pilot, billing_exempt, stripe_customer_id,
                  (stripe_subscription_id IS NOT NULL) AS has_subscription,
                  (invoice_subscription_id IS NOT NULL) AS has_invoice_subscription
           FROM orgs WHERE id = %s""", (org_id,),
    ).fetchone()
    if account is None:
        return None
    # Detail may contain a large team, so roster pages have a separate bounded query.
    agents = conn.execute(
        """SELECT agent_name FROM org_entitlements
           WHERE org_id = %s AND enabled ORDER BY agent_name""", (org_id,),
    ).fetchall()
    from pmo_agents.billing import design_partner
    return {"account": account, "agents": agents, "operations": account_operations(conn, org_id),
            "design_partner": {"term": design_partner.term(conn, org_id), "taken": design_partner.places_taken(conn),
                               "places": design_partner.PLACES, "days": design_partner.TERM_DAYS,
                               "seats": design_partner.TIER.seats}}


def account_operations(conn, org_id) -> dict:
    """Counts and totals an operator needs to run an account: AI spend against its budget, connected
    sources and open support cases. No source text, summaries or names are read."""
    from pmo_agents import usage_meter
    sources = conn.execute(
        "SELECT count(*) FILTER (WHERE enabled) AS enabled, count(*) AS total FROM org_connectors WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    support = conn.execute(
        """SELECT count(*) AS open_cases,
                  count(*) FILTER (WHERE needs_reply_since IS NOT NULL) AS waiting_for_us,
                  count(*) FILTER (WHERE needs_reply_since IS NOT NULL AND response_due_at < now()) AS overdue
           FROM support_cases WHERE org_id = %s AND resolved_at IS NULL""", (org_id,),
    ).fetchone()
    from pmo_agents import source_freshness
    ids = [str(r["id"]) for r in conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND enabled", (org_id,)).fetchall()]
    states = source_freshness.for_org(conn, str(org_id), ids)
    sources = {**dict(sources), "needing_attention": sum(
        1 for s in states.values() if s["state"] in source_freshness.NEEDS_A_PERSON)}
    return {"ai": usage_meter.snapshot(conn, str(org_id), can_see_money=True),
            "sources": sources, "support": dict(support)}


def account_members(conn, org_id, *, page: int = 1) -> dict:
    total = conn.execute(
        "SELECT count(*) AS total FROM user_orgs WHERE org_id = %s", (org_id,),
    ).fetchone()["total"]
    rows = conn.execute(
        """SELECT u.id, u.email, m.is_owner, m.is_admin, m.created_at
           FROM user_orgs m JOIN users u ON u.id = m.user_id
           WHERE m.org_id = %s ORDER BY lower(u.email), u.id LIMIT %s OFFSET %s""",
        (org_id, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    return {"rows": rows, "total": total}
