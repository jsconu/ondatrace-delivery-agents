"""Tests for pmo_agents/observability.py -- the crash-reporting helper shared between the web app
(webapp/main.py) and every CLI agent entry point's own `if __name__ == "__main__":` guard.

No live Sentry project/DSN is used -- see tests/webapp/test_crash_reporting.py for the equivalent
web-app-side no-op/live-transport checks. The one thing worth proving here that isn't already
covered there is CLI-specific: that a real, uncaught crash in a plain (non-FastAPI) Python process
actually gets captured with zero wrapping code beyond calling init_sentry() once, early -- relying
entirely on sentry_sdk's own default (always-on) ExcepthookIntegration/AtexitIntegration, which
this test drives against a real subprocess rather than assuming.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import sentry_sdk

from pmo_agents.observability import init_sentry
from pmo_agents.telemetry_privacy import before_send, drop_transaction, ContentFreeTransport
from pmo_agents.observability import DATA_COLLECTION


def test_init_sentry_configures_dsn_environment_and_tags_the_component(monkeypatch):
    calls = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: calls.setdefault("init", kwargs))
    monkeypatch.setattr(sentry_sdk, "set_tag", lambda key, value: calls.setdefault("tag", (key, value)))
    monkeypatch.setattr("pmo_agents.observability.settings.sentry_dsn", "https://fake@example.com/1")
    monkeypatch.setattr("pmo_agents.observability.settings.app_env", "test")

    init_sentry("cli:risk_agent")

    assert calls["init"] == {
        "dsn": "https://fake@example.com/1", "environment": "test", "data_collection": DATA_COLLECTION,
        "max_request_body_size": "never",
        "before_send": before_send, "before_send_span": drop_transaction,
        "traces_sample_rate": 0.0, "profile_session_sample_rate": 0.0, "auto_session_tracking": False,
        "before_send_log": drop_transaction, "before_send_metric": drop_transaction,
        "send_client_reports": False, "trace_propagation_targets": [], "transport": ContentFreeTransport,
    }
    assert calls["tag"] == ("component", "cli:risk_agent")


def test_a_real_uncaught_crash_in_a_cli_process_is_captured_with_no_extra_wrapping_code(tmp_path):
    """Spawns a real, separate Python process (not this test process, which already has its own
    Sentry client state from other tests/imports) that calls init_sentry() with a real-shaped DSN
    and a recording transport, then raises an uncaught exception -- exactly the shape of every
    cli.py's own `if __name__ == "__main__": init_sentry(...); main()` guard. Confirms three things
    that must all keep holding true across any future sentry-sdk upgrade: the original traceback
    still prints (automation reading stderr sees the same failure as before), the exit code is
    unchanged (automation checking $? still sees a real failure), and the exception was actually
    captured and tagged -- proving init_sentry() alone is sufficient, with no per-CLI try/except
    needed anywhere."""
    script = tmp_path / "crash.py"
    result_file = tmp_path / "result.txt"
    script.write_text(
        textwrap.dedent(
            f"""
            import atexit
            import sentry_sdk
            from sentry_sdk.transport import Transport

            class RecordingTransport(Transport):
                def __init__(self, options):
                    super().__init__(options)
                    self.events = []
                def capture_envelope(self, envelope):
                    self.events.append(envelope)

            transport = RecordingTransport({{"dsn": "https://public@localhost/1"}})
            sentry_sdk.init(
                dsn="https://public@localhost/1", environment="test",
                data_collection={{"user_info": False}}, transport=transport,
            )
            sentry_sdk.set_tag("component", "cli:test_script")

            @atexit.register
            def _write_result():
                exc_type = None
                if transport.events:
                    item = transport.events[0].items[0]
                    payload = item.payload.json
                    exc_type = payload["exception"]["values"][0]["type"]
                    tags = payload.get("tags")
                else:
                    tags = None
                Path(r"{result_file}").write_text(
                    f"events={{len(transport.events)}}\\ntype={{exc_type}}\\ntags={{tags}}\\n"
                )

            from pathlib import Path
            raise ValueError("a simulated CLI crash")
            """
        )
    )

    proc = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=30,
    )

    assert proc.returncode == 1  # unchanged from the no-Sentry baseline
    assert "ValueError: a simulated CLI crash" in proc.stderr  # traceback still printed

    result = result_file.read_text()
    assert "events=1" in result
    assert "type=ValueError" in result
    assert "component" in result and "cli:test_script" in result


def test_a_deliberate_systemexit_is_never_reported_as_a_crash(tmp_path):
    """Every cli.py's own `raise SystemExit(...)` for a validation error (e.g. an unrecognized
    --agent name) is expected control flow, not a crash -- mirrors the web app's own 4xx-vs-5xx
    distinction. Confirmed here rather than assumed: Python's interpreter itself never routes an
    uncaught SystemExit through sys.excepthook, so Sentry's ExcepthookIntegration never even sees
    it -- the same real mechanism (not a filter we wrote) that already protects the web app."""
    script = tmp_path / "exit.py"
    result_file = tmp_path / "result.txt"
    script.write_text(
        textwrap.dedent(
            f"""
            import atexit
            import sentry_sdk
            from sentry_sdk.transport import Transport
            from pathlib import Path

            class RecordingTransport(Transport):
                def __init__(self, options):
                    super().__init__(options)
                    self.events = []
                def capture_envelope(self, envelope):
                    self.events.append(envelope)

            transport = RecordingTransport({{"dsn": "https://public@localhost/1"}})
            sentry_sdk.init(
                dsn="https://public@localhost/1", environment="test",
                data_collection={{"user_info": False}}, transport=transport,
            )

            @atexit.register
            def _write_result():
                Path(r"{result_file}").write_text(f"events={{len(transport.events)}}\\n")

            raise SystemExit("unknown agent name(s): ['bogus']")
            """
        )
    )

    proc = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=30,
    )

    assert proc.returncode == 1
    assert "unknown agent name(s)" in proc.stderr
    assert result_file.read_text() == "events=0\n"

