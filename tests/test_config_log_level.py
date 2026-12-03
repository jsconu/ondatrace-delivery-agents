"""A blank or lower-case LOG_LEVEL never crashes a process at startup."""

import logging

import pytest

from pmo_agents.config import Settings


@pytest.mark.parametrize("raw, expected", [("", "INFO"), ("  ", "INFO"), ("debug", "DEBUG"), ("WARNING", "WARNING")])
def test_log_level_is_normalized(monkeypatch, raw, expected):
    monkeypatch.setenv("LOG_LEVEL", raw)
    level = Settings(_env_file=None).log_level
    assert level == expected
    logging.getLogger("config-test").setLevel(level)  # what basicConfig does; must not raise
