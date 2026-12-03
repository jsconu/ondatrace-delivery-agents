"""Deterministic duplicate-candidate pre-filter — no embeddings infra in this project. Blends a
character-sequence ratio with token (word) overlap. Same split-responsibility pattern as
intake/contradiction.py: this only surfaces scored *candidates*; the semantic "is this really the
same thing" judgment (merge vs. new item vs. link) stays with the model.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


def similarity_score(a: str, b: str) -> dict:
    seq_ratio = SequenceMatcher(None, a.lower(), b.lower()).ratio()

    tokens_a, tokens_b = _tokenize(a), _tokenize(b)
    if not tokens_a or not tokens_b:
        token_overlap = 0.0
    else:
        token_overlap = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)

    combined = 0.5 * seq_ratio + 0.5 * token_overlap
    return {"seq_ratio": seq_ratio, "token_overlap": token_overlap, "combined": combined}


def find_candidates(
    request_text: str, existing_items: list[dict], threshold: float = 0.35, limit: int = 5
) -> list[dict]:
    """existing_items: [{"id", "title", "description"}, ...]. Returns candidates scoring at or
    above `threshold`, sorted by combined score descending, capped at `limit` — each with the
    backlog item id/title and the similarity breakdown so the model can judge whether it's really
    the same request.

    Scores an inbound request against the item's title and description SEPARATELY and keeps the
    better of the two, rather than one blended string — a long description otherwise dilutes the
    score even when the title alone is a near-exact match. This is a recall-oriented pre-filter
    (the model makes the final call), so erring toward surfacing more candidates is the right
    trade-off.
    """
    candidates = []
    for item in existing_items:
        title_scores = similarity_score(request_text, item.get("title", ""))
        desc_scores = similarity_score(request_text, item.get("description", ""))
        best = title_scores if title_scores["combined"] >= desc_scores["combined"] else desc_scores
        if best["combined"] >= threshold:
            candidates.append(
                {
                    "backlog_item_id": item["id"],
                    "title": item.get("title"),
                    **best,
                }
            )
    candidates.sort(key=lambda c: -c["combined"])
    return candidates[:limit]
