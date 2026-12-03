from calibration_pipeline.candidates import load_candidates, merge_new_candidates, save_candidates
from calibration_pipeline.discovery import CandidateSource


def _candidate(url, name="a repo", discovered_at="2026-01-01T00:00:00+00:00"):
    return CandidateSource(
        discovery_source="github", name=name, url=url, declared_license="MIT",
        likely_permissive=True, description="d", keyword_matched="agile", discovered_at=discovered_at,
    )


def test_load_candidates_on_nonexistent_file_returns_empty_list(tmp_path):
    assert load_candidates(tmp_path / "nope.json") == []


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "candidates.json"
    save_candidates([{"url": "https://example.test/a", "name": "a"}], path)

    result = load_candidates(path)
    assert result == [{"url": "https://example.test/a", "name": "a"}]


def test_merge_new_candidates_dedupes_by_url():
    existing = [{"url": "https://example.test/a", "name": "old-name"}]
    new = [_candidate("https://example.test/a", name="new-name"), _candidate("https://example.test/b")]

    merged, new_count = merge_new_candidates(existing, new)

    assert new_count == 1
    urls = {c["url"] for c in merged}
    assert urls == {"https://example.test/a", "https://example.test/b"}


def test_merge_new_candidates_preserves_original_discovered_at_on_repeat_sighting():
    existing = [{"url": "https://example.test/a", "name": "a", "discovered_at": "2026-01-01T00:00:00+00:00"}]
    new = [_candidate("https://example.test/a", discovered_at="2026-06-01T00:00:00+00:00")]

    merged, new_count = merge_new_candidates(existing, new)

    assert new_count == 0
    assert merged[0]["discovered_at"] == "2026-01-01T00:00:00+00:00"
