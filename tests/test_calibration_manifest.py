import re
from pathlib import Path

import pytest

from calibration_pipeline.manifest import SOURCE_REGISTRY, get_source

EXPECTED_NAMES = {
    "hf_pm_llm_dataset", "jira_antony_jr", "montgomery_16org_jira", "tawosi_effort_estimation",
    "satd_issue_tracker", "gao_reports", "standish_chaos", "fake_source",
}


def test_source_registry_has_all_expected_sources():
    assert {s.name for s in SOURCE_REGISTRY} == EXPECTED_NAMES


def test_source_registry_license_statuses_match_doc():
    by_name = {s.name: s for s in SOURCE_REGISTRY}
    assert by_name["gao_reports"].license_status == "public_domain"
    assert by_name["standish_chaos"].license_status == "cite_only"
    assert by_name["fake_source"].license_status == "public_domain"
    # jira_antony_jr: reviewed 2026-09-01 (real Apache-2.0 LICENSE file, verified directly; see
    # SOURCES.md's review record) -- reviewed_approved, not needs_review, and no longer deferred.
    assert by_name["jira_antony_jr"].license_status == "reviewed_approved"
    # hf_pm_llm_dataset: reviewed 2026-09-01 (raw README frontmatter confirms MIT + an explicit
    # "no usage restrictions" statement) -- also reviewed_approved.
    assert by_name["hf_pm_llm_dataset"].license_status == "reviewed_approved"
    needs_review = {"montgomery_16org_jira", "tawosi_effort_estimation", "satd_issue_tracker"}
    for name in needs_review:
        assert by_name[name].license_status == "needs_review"


def test_get_source_returns_matching_spec():
    spec = get_source("fake_source")
    assert spec.name == "fake_source"
    assert spec.fetcher_type == "fake"


def test_get_source_raises_clearly_on_unknown_name():
    with pytest.raises(KeyError):
        get_source("not_a_real_source")


def test_sources_md_lists_the_same_source_names():
    sources_md = Path(__file__).parent.parent / "calibration_pipeline" / "SOURCES.md"
    text = sources_md.read_text()
    listed = set(re.findall(r"^\| `([a-z0-9_]+)` \|", text, flags=re.MULTILINE))
    assert listed == EXPECTED_NAMES
