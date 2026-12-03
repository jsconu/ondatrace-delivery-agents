"""Loads a source's raw fetched data into a list[dict] the normalizer can consume. Needed because
different sources' raw formats genuinely differ -- FakeSource always writes a single issues.json;
a real HTTP-downloaded source can be whatever format it's actually distributed in (here, one large
CSV). pipeline.py/cli.py delegate to this registry instead of assuming "issues.json" for everyone.
"""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path
from typing import Callable

_RESERVOIR_SEED = 42
_DEFAULT_MAX_ROWS = 50_000

# Python's csv module defaults to a 131072-byte field size limit -- real issue descriptions in
# this dataset (pasted logs/stack traces) exceed that. 10_000_000 is comfortably large without
# risking an OverflowError on platforms where the C long is 32-bit (sys.maxsize is not portable
# here on Windows).
csv.field_size_limit(10_000_000)


def load_fake_source_json(raw_dir: Path) -> list[dict]:
    return json.loads((raw_dir / "issues.json").read_text(encoding="utf-8"))


def load_jira_antony_jr_csv(raw_dir: Path, max_rows: int = _DEFAULT_MAX_ROWS) -> list[dict]:
    """Reservoir-samples (Algorithm R, fixed seed -> reproducible given the same file) up to
    max_rows rows from the real ~700K-row CSV. Loading/normalizing/redacting the FULL population
    isn't practical here (multi-GB in memory/on disk once re-serialized as JSON) and isn't what
    doc 08 asks for anyway ("sample down... not the full multi-million-row dataset") -- this caps
    the WORKING population that sample.py's own deterministic stratified sampler then draws its
    final fixture from. One sequential pass, O(max_rows) memory rather than O(n)."""
    rng = random.Random(_RESERVOIR_SEED)
    reservoir: list[dict] = []
    path = raw_dir / "jira_issues.csv"
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for i, row in enumerate(reader):
            if i < max_rows:
                reservoir.append(row)
            else:
                j = rng.randint(0, i)
                if j < max_rows:
                    reservoir[j] = row
    return reservoir


def load_hf_pm_llm_dataset_csv(raw_dir: Path) -> list[dict]:
    """Tiny (12-row) synthetic dataset -- loads the whole file directly, no reservoir sampling
    needed at this scale."""
    path = raw_dir / "projectmanagementllm_dataset.csv"
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


RAW_LOADERS: dict[str, Callable[[Path], list[dict]]] = {
    "fake_source": load_fake_source_json,
    "jira_antony_jr": load_jira_antony_jr_csv,
    "hf_pm_llm_dataset": load_hf_pm_llm_dataset_csv,
}


def load_raw(source_name: str, raw_dir: Path) -> list[dict]:
    loader = RAW_LOADERS.get(source_name)
    if loader is None:
        raise ValueError(f"no raw loader registered for source {source_name!r}")
    return loader(raw_dir)
