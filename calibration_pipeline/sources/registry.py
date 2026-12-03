"""Maps a SourceSpec.fetcher_type to its fetcher constructor. Only "fake" is registered this pass
-- real fetchers (huggingface_hub, git_clone, artifact_link, pdf_fetch) get added here later, one
at a time, once a real download is authorized and its license confirmed. Until then, get_fetcher
raises NotImplementedError for any of them, making "not yet buildable" a machine-checkable property
rather than just a note in SOURCES.md.
"""

from __future__ import annotations

from typing import Callable

from calibration_pipeline.manifest import SourceSpec
from calibration_pipeline.sources.base import SourceFetcher
from calibration_pipeline.sources.fake_source import FakeSource
from calibration_pipeline.sources.http_fetcher import HttpFileFetcher

FETCHER_FACTORIES: dict[str, Callable[[SourceSpec], SourceFetcher]] = {
    "fake": lambda spec: FakeSource(spec.extra.get("scripted_issues"), source_name=spec.name),
    "http_download": lambda spec: HttpFileFetcher(spec.extra.get("urls", []), source_name=spec.name),
}


def get_fetcher(spec: SourceSpec) -> SourceFetcher:
    factory = FETCHER_FACTORIES.get(spec.fetcher_type)
    if factory is None:
        raise NotImplementedError(
            f"no fetcher implemented for {spec.name!r} (fetcher_type={spec.fetcher_type!r}) -- "
            "this source is deferred pending explicit user authorization to download it and a "
            "human confirming its license terms; see calibration_pipeline/SOURCES.md"
        )
    return factory(spec)
