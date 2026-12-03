"""scripts/comparison_replay.py re-scores a saved, judged run with findings filtered out -- no model calls."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import comparison_replay  # noqa: E402

R = ROOT / "benchmarks" / "comparison" / "results" / "2026-10-08" / "heldout-v1"


def _replay(capsys, *extra):
    comparison_replay.main(["--suite", str(ROOT / "benchmarks" / "comparison" / "heldout-v1.json"),
                            "--key", str(R / "blind" / "key.json"), "--answers", str(R / "blind" / "first-pass.json"),
                            "--label", "ondatrace", *extra])
    return capsys.readouterr().out


def test_dropping_findings_rescores_without_touching_what_was_caught(capsys):
    out = _replay(capsys, "--drop-matching", "dated|timestamp|postdate|internal date|date inconsistency")
    assert "false_alarms                   31 -> 16.0" in out and "caught                         19 -> 19.0" in out


def test_metadata_filters_leave_an_older_run_alone_and_say_so(capsys):
    out = _replay(capsys, "--require-threat")
    assert "false_alarms                   31 -> 31.0" in out and "no recorded metadata" in out
