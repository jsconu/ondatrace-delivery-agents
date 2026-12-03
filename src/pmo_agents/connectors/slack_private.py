"""Private Slack channels: only the channel's own members can read what came from it.

An organization-wide Slack source normally reads a public channel, and its messages are open to the
whole organization (inbox_messages.access_mode = 'org'). A private channel's messages are saved as
'restricted' with a reader grant (source_access_grants) for each Ondatrace member whose email matches
a member of the channel in Slack, so nobody sees in Ondatrace what they couldn't read in Slack
(source_access.py applies the grants to every message, and to every finding resting on one).

Membership is re-read from Slack on every sync, and the grants on the channel's earlier messages are
brought in line, so someone who leaves the channel loses access at the next sync. If Slack won't give
the member list (a workspace that installed the app before it asked for users:read.email), every
grant is removed: the channel's messages fail closed until it's fixed, rather than staying open.
"""

from __future__ import annotations

import logging

from pmo_agents.connectors.errors import SlackApiError

log = logging.getLogger(__name__)


def is_private(config: dict | None) -> bool:
    return bool((config or {}).get("is_private"))


def member_user_ids(conn, org_id: str, emails: set[str]) -> set[str]:
    """Ondatrace members of this organization whose email is one of the channel's member emails."""
    if not emails:
        return set()
    rows = conn.execute(
        "SELECT u.id FROM users u JOIN user_orgs uo ON uo.user_id = u.id AND uo.org_id = %s "
        "WHERE lower(u.email) = ANY(%s)",
        (org_id, sorted(emails)),
    ).fetchall()
    return {str(r["id"]) for r in rows}


def refresh_members(conn, org_id: str, connector_id: str, slack_client, bot_token: str,
                    channel_id: str) -> set[str] | None:
    """Who may read this private channel's messages now, with the grants on its earlier messages
    updated to match. None when Slack refused the member list; then no one keeps access."""
    try:
        readers = member_user_ids(conn, org_id, slack_client.channel_member_emails(bot_token, channel_id))
    except SlackApiError as exc:
        log.warning("Private Slack channel members unavailable, its messages are hidden: %s", exc)
        readers = None
    allowed = sorted(readers or ())
    conn.execute(
        "DELETE FROM source_access_grants g USING inbox_messages m "
        "WHERE g.org_id = m.org_id AND g.message_id = m.id AND m.org_id = %s AND m.external_source = %s "
        "AND m.access_mode = 'restricted' AND NOT (g.user_id::text = ANY(%s))",
        (org_id, str(connector_id), allowed),
    )
    if allowed:
        conn.execute(
            "INSERT INTO source_access_grants (org_id, message_id, user_id) "
            "SELECT m.org_id, m.id, u.uid::uuid FROM inbox_messages m CROSS JOIN unnest(%s::text[]) AS u(uid) "
            "WHERE m.org_id = %s AND m.external_source = %s AND m.access_mode = 'restricted' "
            "ON CONFLICT DO NOTHING",
            (allowed, org_id, str(connector_id)),
        )
    return readers
