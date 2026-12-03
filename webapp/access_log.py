"""Keep query strings out of the web server's access log.

Uvicorn logs every request line, query string included. Ours can carry an OAuth authorization code
and state on the provider callbacks, and messages that name an email address ("We emailed a code to
…"). Those don't belong in platform logs, so the access log keeps the path and replaces the query
with "?…". Attached once at import by webapp/main.py; uvicorn has already set up its loggers by then.
"""

from __future__ import annotations

import logging

ACCESS_LOGGER = "uvicorn.access"


class DropQueryString(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's access record args: (client address, method, path with query, HTTP version, status)
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (*args[:2], args[2].split("?", 1)[0] + "?…", *args[3:])
        return True


def install() -> None:
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, DropQueryString) for f in logger.filters):
        logger.addFilter(DropQueryString())
