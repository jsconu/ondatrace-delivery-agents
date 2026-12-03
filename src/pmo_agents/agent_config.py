from typing import Any

import psycopg
from psycopg.types.json import Jsonb


def get_config(
    conn: psycopg.Connection, agent_name: str, config_key: str, org_id: str | None
) -> Any | None:
    """Org-specific override first, else the global default (org_id IS NULL), else None."""
    if org_id is not None:
        row = conn.execute(
            "SELECT config_value FROM agent_config "
            "WHERE agent_name = %s AND config_key = %s AND org_id = %s",
            (agent_name, config_key, org_id),
        ).fetchone()
        if row is not None:
            return row["config_value"]

    row = conn.execute(
        "SELECT config_value FROM agent_config "
        "WHERE agent_name = %s AND config_key = %s AND org_id IS NULL",
        (agent_name, config_key),
    ).fetchone()
    return row["config_value"] if row is not None else None


def set_config(
    conn: psycopg.Connection,
    agent_name: str,
    config_key: str,
    config_value: Any,
    org_id: str | None = None,
) -> None:
    """Upsert. org_id=None writes the global default. The two partial unique indexes
    (agent_config_org_uidx / agent_config_default_uidx) give each branch its own
    ON CONFLICT target — Postgres requires the conflict target to match a specific index."""
    if org_id is None:
        conn.execute(
            "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
            "VALUES (%s, %s, %s, NULL) "
            "ON CONFLICT (agent_name, config_key) WHERE org_id IS NULL "
            "DO UPDATE SET config_value = EXCLUDED.config_value",
            (agent_name, config_key, Jsonb(config_value)),
        )
    else:
        conn.execute(
            "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (agent_name, config_key, org_id) WHERE org_id IS NOT NULL "
            "DO UPDATE SET config_value = EXCLUDED.config_value",
            (agent_name, config_key, Jsonb(config_value), org_id),
        )
