"""Orchestrates the full fetch -> license-gate -> normalize -> redact -> sample -> report chain
for one source. Own local _json_default (dates -> ISO strings) per this codebase's "copy the small
helper, don't invent a universal serializer" convention -- there's no Postgres/Jsonb involved here,
but the same spirit applies to this pipeline's own JSON writer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from calibration_pipeline import license_gate
from calibration_pipeline.manifest import SourceSpec, get_source
from calibration_pipeline.normalize import normalize_source
from calibration_pipeline.raw_loaders import load_raw
from calibration_pipeline.redact import redact_fixture
from calibration_pipeline.report import write_calibration_report
from calibration_pipeline.sample import sample_fixture
from calibration_pipeline.sources.base import FetchResult
from calibration_pipeline.sources.registry import get_fetcher


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


@dataclass
class PipelineResult:
    source_name: str
    fetch: FetchResult
    processed_count: int
    fixture_count: int
    fixture_path: Path
    report_path: Path


def run_pipeline(
    source: str | SourceSpec, raw_dir: Path, processed_dir: Path, fixture_dir: Path, report_dir: Path,
    target_sample_size: int = 100, techdebt_phrases: list[str] | None = None,
) -> PipelineResult:
    """`source` is normally a name looked up in SOURCE_REGISTRY (the CLI's usage); tests may pass
    an ad-hoc SourceSpec directly (e.g. a needs_review fake spec) to exercise the license gate
    without registering a throwaway spec globally."""
    spec = get_source(source) if isinstance(source, str) else source
    source_name = spec.name

    license_gate.check_fetchable(spec)
    fetcher = get_fetcher(spec)
    source_raw_dir = raw_dir / source_name
    fetch_result = fetcher.fetch(source_raw_dir)

    license_gate.check_promotable(spec)
    raw_issues = load_raw(source_name, source_raw_dir)
    normalized = normalize_source(source_name, raw_issues)
    redacted = redact_fixture(source_name, normalized)

    processed_source_dir = processed_dir / source_name
    processed_source_dir.mkdir(parents=True, exist_ok=True)
    (processed_source_dir / "redacted.json").write_text(
        json.dumps(redacted, indent=2, default=_json_default), encoding="utf-8",
    )
    license_gate.write_license_log(processed_source_dir, spec)

    sample = sample_fixture(redacted, target_sample_size, techdebt_phrases)
    fixture_dir.mkdir(parents=True, exist_ok=True)
    fixture_path = fixture_dir / f"{source_name}.json"
    fixture_path.write_text(json.dumps(sample, indent=2, default=_json_default), encoding="utf-8")

    report_path = write_calibration_report(
        report_dir / f"{source_name}_calibration_report.md", source_name, sample, techdebt_phrases,
        data_limitations=spec.extra.get("data_limitations"),
    )

    return PipelineResult(
        source_name=source_name, fetch=fetch_result, processed_count=len(redacted),
        fixture_count=len(sample), fixture_path=fixture_path, report_path=report_path,
    )
