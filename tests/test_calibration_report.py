import statistics

from calibration_pipeline.report import compute_calibration_stats, render_calibration_report_markdown, write_calibration_report
from datetime import datetime

FIXTURE = [
    {"issue_id": "A", "created_at": "2026-01-01T00:00:00", "resolved_at": "2026-01-05T00:00:00",
     "reopened_count": 0, "comments": [], "labels": ["backend"], "linked_issues": []},
    {"issue_id": "B", "created_at": "2026-01-01T00:00:00", "resolved_at": None,
     "reopened_count": 1, "comments": [], "labels": ["backend"], "linked_issues": []},
    {"issue_id": "C", "created_at": "2026-01-01T00:00:00", "resolved_at": "2026-01-11T00:00:00",
     "reopened_count": 2, "comments": [], "labels": ["frontend"], "linked_issues": []},
    {"issue_id": "D", "created_at": "2026-01-01T00:00:00", "resolved_at": None,
     "reopened_count": 3, "comments": [], "labels": ["frontend"], "linked_issues": []},
]


def test_compute_calibration_stats_known_composition():
    stats = compute_calibration_stats(FIXTURE)
    assert stats.n == 4
    assert stats.reopen_rate_pct == 75.0  # 3 of 4 have reopened_count > 0
    assert stats.reopened_count_median == statistics.median([0, 1, 2, 3])
    assert stats.resolved_pct == 50.0  # A and C resolved
    assert stats.label_frequency == {"backend": 2, "frontend": 2}


def test_compute_calibration_stats_cycle_time_none_when_nothing_resolved():
    unresolved = [{**f, "resolved_at": None} for f in FIXTURE]
    stats = compute_calibration_stats(unresolved)
    assert stats.cycle_time_days_median is None


def test_compute_calibration_stats_cycle_time_computed_when_resolved():
    stats = compute_calibration_stats(FIXTURE)
    assert stats.cycle_time_days_median is not None
    assert stats.cycle_time_days_median > 0


def test_render_calibration_report_markdown_includes_sign_off_section():
    stats = compute_calibration_stats(FIXTURE)
    markdown = render_calibration_report_markdown("fake_source", stats, datetime(2026, 1, 1))
    assert "Human sign-off" in markdown
    assert "does not set them" in markdown
    assert "fake_source" in markdown


def test_write_calibration_report_produces_a_real_file(tmp_path):
    path = write_calibration_report(tmp_path / "report.md", "fake_source", FIXTURE)
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert "Calibration Report" in text
    assert "## Human sign-off" in text


def test_render_calibration_report_markdown_with_no_data_limitations_omits_the_warning_section():
    stats = compute_calibration_stats(FIXTURE)
    markdown = render_calibration_report_markdown("fake_source", stats, datetime(2026, 1, 1))
    assert "Data limitations" not in markdown


def test_render_calibration_report_markdown_with_data_limitations_surfaces_them_prominently():
    stats = compute_calibration_stats(FIXTURE)
    markdown = render_calibration_report_markdown(
        "jira_antony_jr", stats, datetime(2026, 1, 1),
        data_limitations=["No reopen-history in this file -- reopened_count is always 0."],
    )
    assert "Data limitations" in markdown
    assert "No reopen-history in this file" in markdown
    assert "Read those numbers as absent" in markdown  # the boilerplate warning text itself


def test_write_calibration_report_threads_data_limitations_through(tmp_path):
    path = write_calibration_report(
        tmp_path / "report.md", "jira_antony_jr", FIXTURE,
        data_limitations=["Some real limitation note."],
    )
    text = path.read_text(encoding="utf-8")
    assert "Some real limitation note." in text


def test_write_calibration_report_is_valid_utf8(tmp_path):
    """Regression test: Path.write_text() without an explicit encoding uses the platform locale
    codec (often cp1252 on Windows), which silently mangles the em-dashes in this report's own
    template into invalid UTF-8 bytes. Reading the file back with strict utf-8 must not raise."""
    path = write_calibration_report(tmp_path / "report.md", "fake_source", FIXTURE)
    text = path.read_text(encoding="utf-8")  # raises UnicodeDecodeError if mis-encoded
    assert "—" in text  # the em-dash used in the report heading/preamble
