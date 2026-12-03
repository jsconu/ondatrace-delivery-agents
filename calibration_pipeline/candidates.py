"""Local-file persistence for discovery.py's candidate leads -- deliberately separate from
manifest.py's SOURCE_REGISTRY, which stays 100% human-curated and git-reviewed-diff-only (see
license_gate.py's own no-override design). discovered_candidates.json is generated/regenerable
state, not a source of truth, so it's gitignored -- same bucket as calibration_pipeline/reports/.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from calibration_pipeline.discovery import CandidateSource

CANDIDATES_PATH = Path(__file__).parent / "discovered_candidates.json"


def load_candidates(path: Path = CANDIDATES_PATH) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def save_candidates(candidates: list[dict], path: Path = CANDIDATES_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(candidates, indent=2, default=str), encoding="utf-8")


def merge_new_candidates(
    existing: list[dict], new: list[CandidateSource],
) -> tuple[list[dict], int]:
    """Dedupes by url -- a URL already known keeps its ORIGINAL discovered_at (first-seen date),
    never overwritten by a later run. Returns (merged_list, new_count_this_run)."""
    by_url = {c["url"]: c for c in existing}
    new_count = 0
    for candidate in new:
        if candidate.url not in by_url:
            by_url[candidate.url] = asdict(candidate)
            new_count += 1
    return list(by_url.values()), new_count
