"""Real fetcher: plain HTTP GET via stdlib urllib (no new dependency -- matches this project's
stdlib-over-new-dependency bias). Downloads one or more files by URL into dest_dir, streamed in
chunks so large files (this pass's first real source is ~787 MB) don't need to fit in memory at
once during download.
"""

from __future__ import annotations

import urllib.request
from datetime import datetime
from pathlib import Path

from calibration_pipeline.sources.base import FetchResult

_CHUNK_SIZE = 1024 * 1024  # 1 MiB


class HttpFileFetcher:
    def __init__(self, urls: list[str], source_name: str):
        self.urls = urls
        self.source_name = source_name

    def fetch(self, dest_dir: Path) -> FetchResult:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for url in self.urls:
            filename = url.rsplit("/", 1)[-1]
            dest_path = dest_dir / filename
            with urllib.request.urlopen(url) as response, open(dest_path, "wb") as f:
                while True:
                    chunk = response.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    f.write(chunk)
        return FetchResult(
            source_name=self.source_name, raw_dir=dest_dir,
            record_count=len(self.urls), fetched_at=datetime.now(),
        )
