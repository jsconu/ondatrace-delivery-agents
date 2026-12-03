"""The `when` template filter shows database timestamps the way a person reads them."""

from datetime import date, datetime, timedelta, timezone

from webapp.templating import format_when


def test_an_aware_timestamp_is_shown_in_utc_with_the_zone_named():
    value = datetime(2026, 9, 26, 7, 40, 34, 285234, tzinfo=timezone(timedelta(hours=-6)))
    assert format_when(value) == "Sep 26, 2026, 1:40 PM UTC"


def test_midnight_and_noon_read_naturally():
    assert format_when(datetime(2026, 1, 5, 0, 5, tzinfo=timezone.utc)) == "Jan 5, 2026, 12:05 AM UTC"
    assert format_when(datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)) == "Jan 5, 2026, 12:00 PM UTC"


def test_missing_values_and_non_timestamps():
    assert format_when(None) == "—"
    assert format_when(date(2026, 10, 2)) == "2026-10-02"
    assert format_when("never") == "never"
