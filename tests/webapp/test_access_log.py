import logging

from webapp.access_log import ACCESS_LOGGER, DropQueryString, install


def _record(path: str) -> logging.LogRecord:
    return logging.LogRecord(ACCESS_LOGGER, logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                             ("1.2.3.4:0", "GET", path, "1.1", 303), None)


def test_query_string_is_dropped_but_the_path_kept():
    record = _record("/oauth/teams/callback?code=SECRET&state=XYZ")
    assert DropQueryString().filter(record) is True
    line = record.getMessage()
    assert "/oauth/teams/callback?…" in line
    assert "SECRET" not in line and "XYZ" not in line


def test_paths_without_a_query_are_untouched():
    record = _record("/healthz")
    DropQueryString().filter(record)
    assert record.getMessage() == '1.2.3.4:0 - "GET /healthz HTTP/1.1" 303'


def test_installed_once_on_the_uvicorn_access_logger():
    import webapp.main  # noqa: F401  (installs at import)
    install()
    filters = [f for f in logging.getLogger(ACCESS_LOGGER).filters if isinstance(f, DropQueryString)]
    assert len(filters) == 1
