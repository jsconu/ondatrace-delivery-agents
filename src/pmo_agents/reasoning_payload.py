"""Lossless request compression: repeated source text is sent once, with every origin retained."""
from __future__ import annotations

from copy import deepcopy


def compact_evidence(seen: list[dict], new: list[dict], facts: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    originals: dict[str, str] = {}
    # Only an identical FULL body can be substituted. A partial quote, paraphrase,
    # normalization or claim never licenses dropping the rest of a source.
    fact_texts = {f['statement']: f['key'] for f in facts or []
                  if isinstance(f.get('statement'), str) and isinstance(f.get('key'), str)}
    result = []
    for item in [*seen, *new]:
        entry = deepcopy(item)
        body = entry.get('text')
        # Short strings cost less than another reference and are left alone.
        if isinstance(body, str) and len(body) >= 200:
            if body in fact_texts:
                entry.pop('text')
                entry['text_fact_ref'] = fact_texts[body]
            elif body in originals:
                entry.pop('text')
                entry['text_ref'] = originals[body]
            else:
                originals[body] = entry['label']
        result.append(entry)
    return result[:len(seen)], result[len(seen):]


def expand_evidence(entries: list[dict], facts: list[dict] | None = None) -> list[dict]:
    """Reference reader for simulations/tests. No guessing or external retrieval."""
    texts = {}
    fact_texts = {f['key']: f['statement'] for f in facts or []}
    result = []
    for item in entries:
        entry = deepcopy(item)
        if 'text_fact_ref' in entry:
            entry['text'] = fact_texts[entry.pop('text_fact_ref')]
        elif 'text_ref' in entry:
            entry['text'] = texts[entry.pop('text_ref')]
        texts[entry['label']] = entry['text']
        result.append(entry)
    return result
