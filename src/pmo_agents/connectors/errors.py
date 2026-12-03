"""Fail-closed exception trio for connector access -- structurally parallel to
entitlements.EntitlementError's missing-row/disabled logic, but kept as distinct types (rather than
one exception with a `reason` string) since callers here plausibly want to react differently to
"no such connector" vs "disabled, re-enable it" vs "wrong category". Deliberately not folded into
`require_entitlement`, since that decorator's (conn, org_id, agent_name) shape doesn't fit a
per-connector-instance check.
"""

from __future__ import annotations


class ConnectorError(Exception):
    pass


class ConnectorNotFoundError(ConnectorError):
    def __init__(self, org_connector_id: str):
        self.org_connector_id = org_connector_id
        super().__init__(f"no connector found with id {org_connector_id!r}")


class ConnectorDisabledError(ConnectorError):
    def __init__(self, org_connector_id: str):
        self.org_connector_id = org_connector_id
        super().__init__(f"connector {org_connector_id!r} is disabled")


class ConnectorCategoryMismatchError(ConnectorError):
    def __init__(self, org_connector_id: str, expected_category: str, actual_category: str):
        self.org_connector_id = org_connector_id
        self.expected_category = expected_category
        self.actual_category = actual_category
        super().__init__(
            f"connector {org_connector_id!r} is category {actual_category!r}, expected {expected_category!r}"
        )


class DraftNotApprovedError(ConnectorError):
    def __init__(self, draft_id: str, approval_status: str):
        self.draft_id = draft_id
        self.approval_status = approval_status
        super().__init__(
            f"draft {draft_id!r} has approval_status {approval_status!r}, must be 'approved' to send"
        )


class SlackApiError(ConnectorError):
    """Slack's own {"ok": false, "error": "..."} in-band failure envelope -- HTTP 200 with a real
    failure inside, so httpx's raise_for_status() alone never catches it (Phase 50). Mirrors
    McpToolError's own typed-error precedent from Phase 45 for a different vendor's failure shape."""

    # Failures only a person can fix (invite the bot, reconnect, grant a permission). The worker records
    # them as failed runs, which Sources and Today show, but doesn't report them to Sentry as crashes.
    NEEDS_PERSON = frozenset({"not_in_channel", "channel_not_found", "is_archived", "invalid_auth",
                              "account_inactive", "token_revoked", "missing_scope", "not_authed"})

    def __init__(self, slack_error_code: str):
        self.slack_error_code = slack_error_code
        self.needs_person = slack_error_code in self.NEEDS_PERSON
        super().__init__(f"Slack API call failed: {slack_error_code!r}")
