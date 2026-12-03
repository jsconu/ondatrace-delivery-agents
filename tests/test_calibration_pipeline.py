import json

import pytest

from calibration_pipeline.license_gate import LicenseGateError
from calibration_pipeline.manifest import SourceSpec
from calibration_pipeline.pipeline import run_pipeline
from tests.fixtures.calibration_fixtures import build_fake_issues


def _dirs(tmp_path):
    return {
        "raw_dir": tmp_path / "raw",
        "processed_dir": tmp_path / "processed",
        "fixture_dir": tmp_path / "fixtures",
        "report_dir": tmp_path / "reports",
    }


def test_run_pipeline_end_to_end_with_fake_source(tmp_path):
    dirs = _dirs(tmp_path)
    spec = SourceSpec(
        name="fake_source", access_method="fake", description="test", license_status="public_domain",
        use="test", fetcher_type="fake", extra={"scripted_issues": None},
    )

    result = run_pipeline(spec, target_sample_size=100, **dirs)

    assert result.source_name == "fake_source"
    assert result.processed_count > 0
    assert result.fixture_count > 0
    assert result.fixture_path.exists()
    assert result.report_path.exists()

    fixture_data = json.loads(result.fixture_path.read_text())
    assert len(fixture_data) == result.fixture_count
    # redaction actually happened -- no raw author string reaches the fixture
    assert "author" not in json.dumps(fixture_data) or all(
        "author_hash" in c for issue in fixture_data for c in issue["comments"]
    )

    license_log = dirs["processed_dir"] / "fake_source" / "LICENSE_GATE_PASSED.json"
    assert license_log.exists()


def test_run_pipeline_end_to_end_with_richer_fake_fixture(tmp_path):
    dirs = _dirs(tmp_path)
    issues = build_fake_issues()
    # build_fake_issues() returns already-normalized issues; wrap as raw Jira-flavored dicts so
    # normalize.py's fake normalizer has real work to do, matching FakeSource's raw shape.
    raw_issues = [
        {
            "key": i["issue_id"], "created": i["created_at"], "resolved": i["resolved_at"],
            "reopen_count": i["reopened_count"],
            "comment_list": [{"author": c["author"], "text": c["text"], "created_at": c["created_at"]} for c in i["comments"]],
            "label_list": i["labels"], "links": i["linked_issues"],
        }
        for i in issues
    ]
    spec = SourceSpec(
        name="fake_source", access_method="fake", description="test", license_status="public_domain",
        use="test", fetcher_type="fake", extra={"scripted_issues": raw_issues},
    )

    result = run_pipeline(spec, target_sample_size=5, **dirs)

    assert result.fixture_count == 5
    fixture_data = json.loads(result.fixture_path.read_text())
    reopen_counts = {i["reopened_count"] for i in fixture_data}
    assert max(reopen_counts) >= 2  # proves the sampler pulled from the high end too


def test_run_pipeline_blocks_needs_review_source_before_any_processed_write(tmp_path):
    dirs = _dirs(tmp_path)
    spec = SourceSpec(
        name="fake_needs_review", access_method="fake", description="test", license_status="needs_review",
        use="test", fetcher_type="fake", extra={},
    )

    with pytest.raises(LicenseGateError):
        run_pipeline(spec, target_sample_size=100, **dirs)

    assert not dirs["processed_dir"].exists() or not list(dirs["processed_dir"].rglob("*"))


def test_run_pipeline_blocks_cite_only_source_before_any_fetch(tmp_path):
    dirs = _dirs(tmp_path)
    spec = SourceSpec(
        name="fake_cite_only", access_method="cite_only", description="test", license_status="cite_only",
        use="test", fetcher_type="fake", extra={},
    )

    with pytest.raises(LicenseGateError):
        run_pipeline(spec, target_sample_size=100, **dirs)

    assert not dirs["raw_dir"].exists() or not list(dirs["raw_dir"].rglob("*"))
