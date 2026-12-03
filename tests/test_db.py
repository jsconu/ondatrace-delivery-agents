from pmo_agents import db


def test_the_connection_pool_is_closed_when_the_process_exits(monkeypatch):
    """The pool keeps worker threads alive, so it has to be closed before the interpreter shuts
    down: left open, Python 3.14 intermittently printed a PythonFinalizationError traceback from
    ConnectionPool.__del__ at the end of a CLI, script or worker run. That symptom was
    timing-dependent and could not be reproduced on demand, so this pins the mechanism (the pool
    registers a close hook, and the hook really closes it) rather than the symptom."""
    registered = []
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setattr(db.atexit, "register", registered.append)

    pool = db.get_pool()
    try:
        assert registered == [db._close_pool]

        db._close_pool()

        assert pool.closed
        assert db._pool is None
    finally:
        if not pool.closed:
            pool.close()
