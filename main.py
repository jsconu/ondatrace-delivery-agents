"""Root-level entry-point shim, purely for Railway/Railpack's own FastAPI auto-detection.

Railpack's Python provider only auto-generates a `uvicorn <module>:app` start command (with
the correct venv/PATH wiring already handled internally) when it finds a root-level
`main.py`/`app.py`. This app's real entry point lives at webapp/main.py -- confirmed via its
own build logs that Railpack correctly detects this as a FastAPI project but can't otherwise
guess the module path. Re-exporting the same `app` object here, rather than fighting Railpack's
auto-detection with a hand-written start command, sidesteps a packaging/PATH mismatch between
build-time and runtime stages seen when overriding startCommand directly (see railpack.json's
own history). Not used anywhere in local development -- `uvicorn webapp.main:app` still works
exactly as before.
"""

from webapp.main import app  # noqa: F401
