import json
import logging
import subprocess
import sys

import pytest

from pmo_agents.worker.log_config import WorkerLogFormatter


@pytest.mark.parametrize('level,expected', [(logging.DEBUG, 'debug'), (logging.INFO, 'info'),
    (logging.WARNING, 'warn'), (logging.ERROR, 'error'), (logging.CRITICAL, 'error')])
def test_platform_severity_and_message_survive_formatting(level, expected):
    record = logging.LogRecord('worker', level, __file__, 1, 'job %s: café\nnext line', ('sync',), None)
    line = WorkerLogFormatter().format(record)
    assert len(line.splitlines()) == 1
    payload = json.loads(line)
    assert payload['level'] == expected
    assert payload['message'] == 'job sync: café\nnext line'


def test_exceptions_remain_available_without_breaking_json_lines():
    try:
        raise RuntimeError('test-only failure')
    except RuntimeError:
        record = logging.LogRecord('worker', logging.ERROR, __file__, 1, 'tick failed', (), sys.exc_info())
    line = WorkerLogFormatter().format(record)
    assert len(line.splitlines()) == 1
    assert 'RuntimeError: test-only failure' in json.loads(line)['exception']


def test_actual_worker_logging_uses_stdout_with_correct_severities():
    result = subprocess.run([sys.executable, '-c',
        "from pmo_agents.worker.log_config import configure_logging; import logging; "
        "configure_logging('INFO'); logging.info('healthy'); logging.warning('attention'); logging.error('failed')"],
        capture_output=True, text=True, check=True)
    assert result.stderr == ''
    assert [json.loads(line)['level'] for line in result.stdout.splitlines()] == ['info', 'warn', 'error']
