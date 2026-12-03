"""Single-line structured logs with explicit platform severity."""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone


class WorkerLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        level = ('error' if record.levelno >= logging.ERROR else
                 'warn' if record.levelno >= logging.WARNING else
                 'info' if record.levelno >= logging.INFO else 'debug')
        payload = {
            'level': level, 'message': record.getMessage(), 'logger': record.name,
            'timestamp': datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
        }
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        if record.stack_info:
            payload['stack'] = self.formatStack(record.stack_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(WorkerLogFormatter())
    logging.basicConfig(level=level, handlers=[handler])
