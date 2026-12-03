"""Typed, fail-closed errors for calendar sync -- mirrors connectors/errors.py's own instinct that
a real-world-consequence failure gets a readable, catchable error, never a raw exception leak.
"""

from __future__ import annotations


class CalendarAuthError(Exception):
    """A token refresh call itself failed -- the connection is dead (revoked/expired refresh
    token). Callers should surface "please reconnect your calendar," never a raw crash."""


class CalendarEventNotFoundError(Exception):
    """update_event's target no longer exists on the provider side (e.g. deleted externally)."""
