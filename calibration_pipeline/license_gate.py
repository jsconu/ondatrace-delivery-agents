"""Hard license enforcement, not a warning. Two gate points, deliberately not the same check:

- check_fetchable blocks ONLY cite_only. needs_review and public_domain both proceed to fetch --
  fetching a needs_review source's raw data is precisely how a human gets the actual LICENSE file
  needed to review it in the first place (per the doc's own per-row notes, e.g. "check repo LICENSE
  file directly"). cite_only is stricter: per the doc's own text ("only use publicly-cited summary
  figures... don't attempt to acquire [the report]"), there is no "source report" to ingest at all
  for a cite_only source -- a human transcribes cited figures directly into the calibration report.
- check_promotable hard-blocks anything except public_domain/reviewed_approved from reaching
  processed/. There is deliberately NO override parameter -- the only way to unblock a
  needs_review source is a human editing SOURCE_REGISTRY in manifest.py and committing that
  change (a reviewable git diff *is* the sign-off record), never a runtime flag an LLM could flip
  unilaterally.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from calibration_pipeline.manifest import SourceSpec


class LicenseGateError(Exception):
    pass


def check_fetchable(spec: SourceSpec) -> None:
    if spec.license_status == "cite_only":
        raise LicenseGateError(
            f"{spec.name!r} is cite_only -- never fetched as raw data; add its cited figures "
            "directly to the calibration report's manual-citations section instead"
        )


def check_promotable(spec: SourceSpec) -> None:
    if spec.license_status not in ("public_domain", "reviewed_approved"):
        raise LicenseGateError(
            f"{spec.name!r} has license_status={spec.license_status!r}; a human must review its "
            "license and flip SOURCE_REGISTRY's status to 'public_domain' or 'reviewed_approved' "
            "in manifest.py before it can be promoted past raw/ into processed/"
        )


def write_license_log(processed_dir: Path, spec: SourceSpec) -> Path:
    """The doc's 'checked and logged' as a literal artifact. Only ever called after
    check_promotable has already succeeded."""
    processed_dir.mkdir(parents=True, exist_ok=True)
    path = processed_dir / "LICENSE_GATE_PASSED.json"
    path.write_text(json.dumps(
        {
            "source_name": spec.name,
            "license_status": spec.license_status,
            "checked_at": datetime.now().isoformat(),
        },
        indent=2,
    ), encoding="utf-8")
    return path
