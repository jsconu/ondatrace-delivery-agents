"""Maps a request path to a Sensei content page_key -- computed from the URL itself so the widget
needs zero per-route wiring (no route file anywhere has to declare "I am page X"). Order doesn't
matter for correctness here since every pattern is fully anchored (^...$); a path matching none of
these falls back to "general" so Sensei never has literally nothing to show."""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^/orgs/[^/]+/(getting-started|today)$"), "getting_started"),
    (re.compile(r"^/orgs/[^/]+/projects/[^/]+/task-updates$"), "task_updates"),
    (re.compile(r"^/orgs/[^/]+/projects/[^/]+/backlog$"), "backlog"),
    (re.compile(r"^/orgs/[^/]+/projects/[^/]+/resources$"), "resources"),
    (re.compile(r"^/orgs/[^/]+/projects/[^/]+/schedule$"), "schedule"),
    (re.compile(r"^/orgs/[^/]+/ranking$"), "ranking"),
    (re.compile(r"^/orgs/[^/]+/portfolio(/health)?$"), "portfolio"),
    (re.compile(r"^/orgs/[^/]+/projects/[^/]+$"), "project_detail"),
]


def page_key_for_path(path: str) -> str:
    for pattern, key in _PATTERNS:
        if pattern.match(path):
            return key
    return "general"
