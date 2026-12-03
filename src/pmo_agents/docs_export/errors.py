"""Typed, fail-closed errors for docs export -- mirrors calendar_sync/errors.py's/email_sync/
errors.py's own CalendarAuthError/EmailAuthError and CalendarEventNotFoundError exactly."""

from __future__ import annotations


class DocsAuthError(Exception):
    """A token refresh call itself failed -- the connection is dead (revoked/expired refresh
    token). Callers should surface "please reconnect your docs account," never a raw crash."""


class DocumentNotFoundError(Exception):
    """update_document's target no longer exists on the provider side (e.g. deleted externally)."""
