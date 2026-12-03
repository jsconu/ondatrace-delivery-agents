def seed_agent_billing_plan(
    conn, agent_name: str, stripe_price_id: str, display_name: str | None = None,
    monthly_price_cents: int = 1000, description: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO agent_billing_plans (agent_name, stripe_price_id, display_name, monthly_price_cents, description) "
        "VALUES (%s, %s, %s, %s, %s)",
        (agent_name, stripe_price_id, display_name or agent_name, monthly_price_cents, description),
    )
