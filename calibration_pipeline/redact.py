"""De-identifies personal identifiers before normalized data becomes a fixture used in prompts or
eval. Catches: comments[].author (structured field) and any email-shaped substring inside
comments[].text (free text). Known, stated limitation: free-text names without a recognizable
pattern (e.g. "ask Bob about this") are NOT reliably detectable without NER -- not silently claimed
as solved.

Hashes rather than strips: a per-source-salted hash preserves the "same person comments repeatedly
across issues" signal real fixtures need (useful structural realism for eval), while the literal
identifier never appears in the output.
"""

from __future__ import annotations

import hashlib
import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _pseudonym(source_name: str, identifier: str) -> str:
    digest = hashlib.sha256(f"{source_name}:{identifier}".encode()).hexdigest()[:12]
    return f"author_{digest}"


def redact_comment(source_name: str, comment: dict) -> dict:
    author = comment.get("author")
    return {
        "author_hash": _pseudonym(source_name, author) if author else None,
        "text": EMAIL_RE.sub(lambda m: _pseudonym(source_name, m.group(0)), comment.get("text", "")),
        "created_at": comment.get("created_at"),
    }


def redact_issue(source_name: str, issue: dict) -> dict:
    redacted = dict(issue)
    redacted["comments"] = [redact_comment(source_name, c) for c in issue.get("comments", [])]
    return redacted


def redact_fixture(source_name: str, issues: list[dict]) -> list[dict]:
    return [redact_issue(source_name, i) for i in issues]
