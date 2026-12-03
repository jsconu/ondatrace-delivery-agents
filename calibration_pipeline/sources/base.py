"""SourceFetcher protocol -- the interface a real fetcher (huggingface_hub download, git clone,
PDF fetch) will implement later, one at a time, once a real download is authorized and its license
confirmed. Only FakeSource implements it this pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


@dataclass
class FetchResult:
    source_name: str
    raw_dir: Path
    record_count: int
    fetched_at: datetime


class SourceFetcher(Protocol):
    def fetch(self, dest_dir: Path) -> FetchResult: ...
