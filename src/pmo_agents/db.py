import atexit
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from pmo_agents.config import settings

_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        # Without this the pool's worker threads are still running when the interpreter shuts
        # down, and on Python 3.14 ConnectionPool.__del__ then prints a PythonFinalizationError
        # traceback at the end of every CLI, script and worker run.
        atexit.register(_close_pool)
    return _pool


def _close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    with get_pool().connection() as conn:
        yield conn
