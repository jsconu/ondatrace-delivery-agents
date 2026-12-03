import json

import pytest

from calibration_pipeline.license_gate import LicenseGateError, check_fetchable, check_promotable, write_license_log
from calibration_pipeline.manifest import SourceSpec


def _spec(license_status, fetcher_type="fake"):
    return SourceSpec(
        name="test_spec", access_method="fake", description="test", license_status=license_status,
        use="test", fetcher_type=fetcher_type,
    )


def test_check_fetchable_blocks_cite_only():
    with pytest.raises(LicenseGateError):
        check_fetchable(_spec("cite_only"))


def test_check_fetchable_allows_needs_review_and_public_domain():
    check_fetchable(_spec("needs_review"))  # does not raise
    check_fetchable(_spec("public_domain"))  # does not raise


def test_check_promotable_blocks_everything_except_public_domain_and_reviewed_approved():
    with pytest.raises(LicenseGateError):
        check_promotable(_spec("needs_review"))
    with pytest.raises(LicenseGateError):
        check_promotable(_spec("cite_only"))
    check_promotable(_spec("public_domain"))  # does not raise
    check_promotable(_spec("reviewed_approved"))  # does not raise


def test_write_license_log_writes_expected_marker(tmp_path):
    spec = _spec("public_domain")
    path = write_license_log(tmp_path / "processed" / spec.name, spec)
    assert path.exists()
    data = json.loads(path.read_text())
    assert data["source_name"] == "test_spec"
    assert data["license_status"] == "public_domain"
    assert "checked_at" in data
