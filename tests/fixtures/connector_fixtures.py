"""Seeding helper for connector tests. Wraps connectors.tools.create_org_connector directly (the
established reuse-the-real-function fixture norm, same as comms_fixtures.py calling
risk_agent.tools.upsert_risk_from_candidate) rather than duplicating the insert SQL.
"""

from __future__ import annotations

from pmo_agents.connectors.tools import create_org_connector


def seed_org_connector(
    conn, org_id, project_id, connector_type: str, category: str,
    config: dict | None = None, credentials: dict | None = None, enabled: bool = True,
) -> str:
    return create_org_connector(
        conn, org_id, project_id, connector_type, category,
        config=config, credentials=credentials, enabled=enabled,
    )
