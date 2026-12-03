"""Bounded deterministic selection over already authorized evidence and facts.

No embeddings or model calls. Project overlap and distinctive terms from recent
sources bring older support into view; current changes retain reserved capacity.
Ranking is relevance, not confidence or a claim that an old statement is current.
"""
from __future__ import annotations

import re

STOP = frozenset('about after again also before current daily delivery email from have into message '
                 'monday monthly next notes project report routine status team that their them then '
                 'there these this today update updates weekly were what when where which with work'.split())


def terms(text):
    return {s.lower() for s in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", text or '')
            if s.lower() not in STOP}


def anchors(rows):
    """Stable recent anchors avoid a selected/unselected-source feedback loop."""
    seeds = rows[:40]
    projects = {str(p).casefold() for r in seeds for p in r.get('projects') or []}
    words = set().union(*(terms(r.get('body')) for r in seeds)) if seeds else set()
    return projects, words


def select_evidence(rows, *, max_messages, max_chars):
    projects, words = anchors(rows[:max(1, max_messages * 3 // 5)])
    def relevance(r):
        overlap = len(projects & {str(p).casefold() for p in r.get('projects') or []})
        return overlap * 20 + min(12, len(words & terms(r.get('body'))))

    # Input is newest first. Stable sorting preserves recency within a relevance tier.
    fresh_slots = max(1, max_messages * 3 // 5)
    fresh = rows[:fresh_slots]
    past = sorted(rows[fresh_slots:], key=relevance, reverse=True)
    chosen, ids, size = [], set(), 0
    def add(candidates, count_limit, char_limit):
        nonlocal size
        for row in candidates:
            if len(chosen) >= count_limit:
                break
            if str(row['id']) in ids:
                continue
            length = len(row.get('body') or '')
            if size + length > char_limit:
                continue  # an oversized candidate must not hide later small corrections
            chosen.append(row)
            ids.add(str(row['id']))
            size += length
    add(fresh, max(1, max_messages * 3 // 5), max_chars * 3 // 5)
    add(past, max_messages, max_chars)
    add(fresh, max_messages, max_chars)
    return sorted(chosen, key=lambda r: (r['at'], str(r['id'])))


def rank_facts(rows, open_keys, evidence, project_names, max_facts):
    projects, words = anchors(list(reversed(evidence or [])))
    direct_ids = {str(pid) for pid, name in project_names.items() if name.casefold() in projects}
    neighbors = set()
    for row in rows:
        ids = {str(p) for p in row.get('project_ids') or []}
        if row.get('kind') == 'dependency' and ids & direct_ids:
            neighbors.update(ids - direct_ids)
    def relevance(r):
        ids = {str(p) for p in r.get('project_ids') or []}
        names = {project_names.get(str(p), '').casefold() for p in r.get('project_ids') or []}
        return (len(projects & names) * 20 + min(12, len(words & terms(r.get('statement'))))
                + (15 if ids & neighbors and r.get('kind') in ('dependency', 'commitment', 'date', 'assignment') else 0))
    relevant = sorted(rows, key=relevance, reverse=True)
    # Reserve a fifth of capacity for relevant facts that have no existing alert.
    # Otherwise a full set of old open alerts can monopolize all memory capacity.
    reserved = [r for r in relevant if r['fact_key'] not in open_keys and relevance(r) > 0][:max(1, max_facts // 5)]
    keys = {r['fact_key'] for r in reserved}
    pinned = [r for r in relevant if r['fact_key'] in open_keys and r['fact_key'] not in keys]
    keys.update(r['fact_key'] for r in pinned)
    return reserved + pinned + [r for r in relevant if r['fact_key'] not in keys]
