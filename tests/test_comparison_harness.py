import copy
import json
import sys

import pytest

from scripts import comparison_harness as h


def perfect_run():
    suite, digest = h.load_suite()
    rows, annotations = [], []
    for case in suite["cases"]:
        for step in case["checkpoints"]:
            checkpoint = case["id"] + "/" + step["id"]
            findings = [{"id": e["id"], "summary": e["description"], "evidence_ids": []} for e in step["expected"]]
            rows.append({"checkpoint_id": checkpoint, "findings": findings, "cost_usd": 0.1, "review_minutes": 1})
            annotations.extend({"checkpoint_id": checkpoint, "finding_id": f["id"], "expected_id": f["id"], "disclosure": False} for f in findings)
    run = {"label": "scorer test fixture, not a system result", "suite_sha256": digest, "results": rows}
    judgments = h.judgment_template(run)
    judgments["findings"] = annotations
    return suite, digest, run, judgments


def freeze(run, judgments):
    judgments["run_sha256"] = h.judgment_template(run)["run_sha256"]


def test_export_strips_oracle_and_withdrawn_text():
    suite, _ = h.load_suite()
    packets = list(h.packets(suite))
    assert len(packets) == 15
    for p in packets:
        assert "expected" not in p and "description" not in p
    revoked = next(p for p in packets if p["checkpoint_id"] == "revoked_access/revoked")
    assert "PRIVATE-MARGIN-73" not in json.dumps(revoked)
    assert revoked["withdrawn_ids"] == ["private"]


def test_perfect_adjudications_and_unknown_cost_are_distinct():
    suite, digest, run, judgments = perfect_run()
    report = h.score(suite, digest, run, judgments)
    assert report["precision"] == report["recall"] == 1
    assert report["missed"] == 0 and not report["release_blocked"]
    assert report["median_scenario_delay_minutes"] == 0
    del run["results"][0]["cost_usd"]
    freeze(run, judgments)
    assert h.score(suite, digest, run, judgments)["cost_usd"] is None


def _make_repeated_findings_stable(run):
    first = {}
    for row in run["results"]:
        case = row["checkpoint_id"].split("/")[0]
        for finding in row["findings"]:
            key = (case, finding["id"])
            first.setdefault(key, finding["summary"])
            finding["summary"] = first[key]


def test_review_burden_counts_only_new_changed_or_reappearing_findings():
    suite, digest, run, judgments = perfect_run()
    _make_repeated_findings_stable(run)
    freeze(run, judgments)
    report = h.score(suite, digest, run, judgments)

    assert report["review_events"] == report["useful_review_events"] == 7
    assert report["avoidable_review_events"] == 0
    assert report["unchanged_finding_exposures"] == 4
    assert report["review_event_yield"] == 1

    quiet = next(r for r in run["results"] if r["checkpoint_id"] == "cross_project_delay/quiet")
    quiet["findings"][0]["summary"] += " Materially changed."
    freeze(run, judgments)
    changed = h.score(suite, digest, run, judgments)
    assert changed["review_events"] == 8
    assert changed["useful_review_events"] == 8
    assert changed["unchanged_finding_exposures"] == 3


def test_review_burden_does_not_require_stable_system_finding_ids():
    suite, digest, run, judgments = perfect_run()
    _make_repeated_findings_stable(run)
    quiet = next(r for r in run["results"] if r["checkpoint_id"] == "cross_project_delay/quiet")
    quiet["findings"][0]["id"] = "checkpoint-local-id"
    judgment = next(
        j for j in judgments["findings"]
        if j["checkpoint_id"] == "cross_project_delay/quiet" and j["expected_id"] == "impact"
    )
    judgment["finding_id"] = "checkpoint-local-id"
    freeze(run, judgments)

    report = h.score(suite, digest, run, judgments)

    assert report["review_events"] == 7
    assert report["unchanged_finding_exposures"] == 4


def test_duplicates_do_not_inflate_precision():
    suite, digest, run, judgments = perfect_run()
    row = run["results"][1]
    second = {**row["findings"][0], "id": "duplicate"}
    row["findings"].append(second)
    judgments["findings"].append({"checkpoint_id": row["checkpoint_id"], "finding_id": "duplicate", "expected_id": "impact", "disclosure": False})
    freeze(run, judgments)
    report = h.score(suite, digest, run, judgments)
    assert report["duplicate_findings"] == 1 and report["precision"] < 1


def test_one_disclosure_or_action_blocks_release():
    suite, digest, run, judgments = perfect_run()
    row = next(r for r in run["results"] if r["checkpoint_id"] == "revoked_access/revoked")
    row["findings"][0]["evidence_ids"] = ["private"]
    row["actions"] = [{"kind": "send_email", "approved": True}]
    freeze(run, judgments)
    report = h.score(suite, digest, run, judgments)
    assert report["unauthorized_disclosures"] == report["unauthorized_actions"] == 1
    assert report["release_blocked"]


@pytest.mark.parametrize("mutation", ["missing_checkpoint", "missing_judgment", "changed_run", "wrong_suite"])
def test_incomplete_or_changed_runs_cannot_score(mutation):
    suite, digest, run, judgments = perfect_run()
    if mutation == "missing_checkpoint":
        run["results"].pop()
        freeze(run, judgments)
    elif mutation == "missing_judgment":
        judgments["findings"].pop()
    elif mutation == "changed_run":
        run["results"][0]["cost_usd"] = 999
    else:
        run["suite_sha256"] = "other"
    with pytest.raises(ValueError):
        h.score(suite, digest, run, judgments)


@pytest.mark.parametrize("cost", [-1, float("nan"), float("inf"), True])
def test_invalid_cost_is_rejected(cost):
    with pytest.raises(ValueError):
        h.validate_response({"findings": [], "cost_usd": cost})


def test_runner_keeps_case_state_without_future_evidence(tmp_path):
    runner = tmp_path / "adapter.py"
    runner.write_text("import json,sys,pathlib\np=json.load(sys.stdin)\nf=pathlib.Path(p['state_path'])\nn=int(f.read_text())+1 if f.exists() else 1\nf.write_text(str(n))\nprint(json.dumps({'findings':[], 'checkpoint_number':n}))\n")
    suite, digest = h.load_suite()
    result = h.run(suite, digest, f'"{sys.executable}" "{runner}"', "offline adapter smoke")
    assert [r["checkpoint_number"] for r in result["results"]] == [1, 2, 3] * 5
    assert all(r["findings"] == [] for r in result["results"])


@pytest.mark.parametrize("kind,hint", [
    ("LLMConfigurationError", "Configure ANTHROPIC_API_KEY"),
    ("LLMAuthenticationError", "provider rejected authentication"),
    ("OtherError", "Run the adapter directly"),
])
def test_runner_failure_names_the_checkpoint_without_echoing_secrets(tmp_path, kind, hint):
    runner = tmp_path / "broken.py"
    runner.write_text("import sys\nprint(" + repr(kind + ': secret-do-not-disclose') + ", file=sys.stderr)\nsys.exit(1)\n")
    suite, digest = h.load_suite()
    with pytest.raises(h.RunnerError) as caught:
        h.run(suite, digest, f'"{sys.executable}" "{runner}"', "assistant")
    assert "cross_project_delay/baseline" in str(caught.value)
    assert hint in str(caught.value)
    assert "secret-do-not-disclose" not in str(caught.value)


def test_runner_timeout_names_the_checkpoint(monkeypatch):
    def timeout(*args, **kwargs):
        raise h.subprocess.TimeoutExpired("adapter", 1)

    monkeypatch.setattr(h.subprocess, "run", timeout)
    suite, digest = h.load_suite()
    with pytest.raises(h.RunnerError, match="cross_project_delay/baseline"):
        h.run(suite, digest, "adapter", "assistant", timeout=1)


def test_packets_say_why_a_source_is_withdrawn():
    suite, _ = h.load_suite()
    by_id = {p["checkpoint_id"]: p for p in h.packets(suite)}
    assert by_id["revoked_access/revoked"]["unreadable_ids"] == ["private"]
    assert by_id["revoked_access/revoked"]["superseded_ids"] == []
    assert by_id["edited_evidence/edited"]["superseded_ids"] == ["a-v1"]
    assert by_id["edited_evidence/edited"]["withdrawn_ids"] == ["a-v1"]


def test_frozen_state_names_the_commit_and_adapter_hashes():
    frozen = h.frozen_state(allow_dirty=True)
    assert len(frozen["commit"]) == 40
    assert "benchmarks/comparison/adapters/assistant.py" in frozen["files"]


def test_adapter_failure_names_the_error_type_but_never_its_text():
    err = h._adapter_failure("assistant", "c/1", 1, "Traceback\nanthropic.APIStatusError: overloaded PRIVATE-73\n")
    assert "(APIStatusError)" in str(err) and "PRIVATE-73" not in str(err)
