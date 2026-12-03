"""Typed, fail-closed error for email sync -- mirrors calendar_sync/errors.py's
CalendarAuthError exactly, for the identical reason (a token refresh call failing means the
connection is dead and needs a real reconnect, never a raw exception leak)."""

from __future__ import annotations

from pmo_agents.connectors.errors import ConnectorError


class ExpiredEmailCursor(ConnectorError):
    """A documented history expiration, not a generic paging or authentication failure."""


class EmailAuthError(Exception):
    """A token refresh call itself failed -- the connection is dead (revoked/expired refresh
    token). Callers should surface "please reconnect your email," never a raw crash."""
