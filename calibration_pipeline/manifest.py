"""The ingestion manifest (doc 08's Source Registry table, made real and loadable). Plain Python
constant, not YAML/JSON -- matches this project's existing small-structured-config precedent
(status_agent/risk_agent's DEFAULT_THRESHOLDS, connectors.registry.CONNECTOR_FACTORIES): git-diffable,
directly importable, and testable without a file-parsing step.

Every non-fake fetcher_type below is deliberately UNREGISTERED in sources/registry.py's
FETCHER_FACTORIES -- "not yet buildable" is a machine-checkable property (get_fetcher raises
NotImplementedError), not just a prose note that could silently drift. See SOURCES.md for the
deferred-work checklist for each real source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

LicenseStatus = Literal["needs_review", "public_domain", "reviewed_approved", "cite_only"]
# "public_domain": no copyright at all (e.g. U.S. government works).
# "reviewed_approved": IS copyrighted, but a human reviewed its actual license (e.g. a real
# permissive OSS license like Apache-2.0/MIT) and confirmed it's fine for our use -- distinct from
# "public_domain" because that term means something legally specific this isn't. Both statuses pass
# license_gate.check_promotable; "needs_review" and "cite_only" never do.


@dataclass(frozen=True)
class SourceSpec:
    name: str
    access_method: str
    description: str
    license_status: LicenseStatus
    use: str
    fetcher_type: str
    extra: dict = field(default_factory=dict)


SOURCE_REGISTRY: list[SourceSpec] = [
    SourceSpec(
        name="hf_pm_llm_dataset",
        access_method="http_download",
        description=(
            "HF ai-in-projectmanagement/ProjectManagementLLM_dataset -- synthetic EVM metrics, "
            "2 projects/10 tasks (12 rows total). License reviewed 2026-09-01: raw README "
            "frontmatter confirms `license: MIT`, plus an explicit statement that the data is "
            "synthetic with no usage restrictions. See SOURCES.md for the review record. Downloaded "
            "directly via HTTP (no huggingface_hub dependency needed for a single small CSV)."
        ),
        license_status="reviewed_approved",
        use=(
            "Low priority -- confirmed MIT and reviewed, but very small standalone value (12 rows) "
            "and a genuinely different shape than the issue-tracker schema (EVM cost/schedule "
            "variance per task, not issues) -- see the normalizer's own data_limitations note."
        ),
        fetcher_type="http_download",
        extra={
            "urls": [
                "https://huggingface.co/datasets/ai-in-projectmanagement/ProjectManagementLLM_dataset/resolve/main/projectmanagementllm_dataset.csv"
            ],
            "data_limitations": [
                "This dataset has no issue-tracker concept at all -- no created_at/resolved_at/"
                "reopened_count/comments/linked_issues exist in the source data. issue_id is "
                "synthesized from project+task+row-index (not a real external identifier); "
                "labels holds the project name (the one real categorical field available).",
                "Only 12 rows total -- too small for any meaningful stratified sampling; the "
                "'fixture' is effectively the full dataset, not a representative sample of a "
                "larger population.",
                "This source's real value (if any) is the Cost Variance/Schedule Variance numbers "
                "themselves, which aren't part of the common schema at all and aren't reflected in "
                "the calibration report -- inspect tests/fixtures/calibration/hf_pm_llm_dataset.json "
                "directly if those numbers matter for EVM-related calibration work.",
            ],
        },
    ),
    SourceSpec(
        name="jira_antony_jr",
        access_method="http_download",
        description=(
            "antony-jr/jira-dataset (GitHub) -- Apache/Spring/JBoss/CodeHaus Jira export, CSV. "
            "License reviewed 2026-09-01: real Apache-2.0 LICENSE file at repo root (verified via "
            "raw file fetch), repo's only substantive content is the dataset itself, no competing "
            "notice restricting the data separately from the code. Approved by the user for "
            "internal derivative/statistical use with attribution; see SOURCES.md for the full "
            "review record and the Ortu et al. citation."
        ),
        license_status="reviewed_approved",
        use="Risk Agent rubric calibration (reopen rates, dependency delay patterns)",
        fetcher_type="http_download",
        extra={
            "urls": ["https://github.com/antony-jr/jira-dataset/releases/download/v1/jira_issues.csv"],
            "data_limitations": [
                "No reopen-history/changelog in this release asset -- reopened_count is always 0 "
                "(not tracked in this file, not a confirmed zero-reopen finding).",
                "No comments column in this file -- technical-debt language density is always 0 "
                "for the same reason (not tracked, not a confirmed absence of debt language).",
                "No issue-links column in this file -- dependency chain depth is always 0 (not "
                "tracked, not a confirmed absence of dependencies).",
                "Resolved %, cycle time, and label (type/priority) frequency ARE real, computed "
                "from actual columns in this data.",
            ],
        },
    ),
    SourceSpec(
        name="montgomery_16org_jira",
        access_method="artifact_link",
        description=(
            "Montgomery et al. 16-org Jira dataset (MSR 2022 paper artifact) -- 2.7M issues, "
            "32M changes, 9M comments, 1M issue links"
        ),
        license_status="needs_review",
        use="Risk Agent rubric calibration, Status Agent narrative-language examples",
        fetcher_type="artifact_link",
    ),
    SourceSpec(
        name="tawosi_effort_estimation",
        access_method="artifact_link",
        description="Tawosi et al. effort-estimation Jira corpus -- ~500K issues, 44 open-source agile projects",
        license_status="needs_review",
        use="Effort-estimation calibration for Backlog/BA Agent's t-shirt sizing",
        fetcher_type="artifact_link",
    ),
    SourceSpec(
        name="satd_issue_tracker",
        access_method="git_clone",
        description=(
            "Self-Admitted Technical Debt dataset (yikun-li/satd-issue-tracker-data) -- labeled "
            "technical-debt language in issues (Camel, Chromium, Gerrit, Hadoop, HBase, Impala, Thrift)"
        ),
        license_status="needs_review",
        use="Risk Agent technical-debt language detector",
        fetcher_type="git_clone",
    ),
    SourceSpec(
        name="gao_reports",
        access_method="pdf_fetch",
        description="GAO reports (files.gao.gov) -- federal IT project failure case studies, narrative not structured data",
        license_status="public_domain",
        use="Qualitative rubric calibration only -- not for direct text reuse in customer-facing output",
        fetcher_type="pdf_fetch",
    ),
    SourceSpec(
        name="standish_chaos",
        access_method="cite_only",
        description="Standish Group CHAOS figures -- aggregate % overrun stats, secondary citations only",
        license_status="cite_only",
        use="Reference stats for 'what counts as alarming' thresholds, not training text",
        fetcher_type="cite_only",
    ),
    SourceSpec(
        name="fake_source",
        access_method="fake",
        description="Synthetic in-repo issue-tracker fixture proving the pipeline end-to-end",
        license_status="public_domain",
        use="Pipeline self-test / CI -- not a real dataset",
        fetcher_type="fake",
    ),
]

_BY_NAME = {spec.name: spec for spec in SOURCE_REGISTRY}


def get_source(name: str) -> SourceSpec:
    try:
        return _BY_NAME[name]
    except KeyError:
        raise KeyError(
            f"no source named {name!r} in SOURCE_REGISTRY; known sources: {sorted(_BY_NAME)}"
        ) from None
