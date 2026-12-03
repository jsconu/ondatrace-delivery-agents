"""The blind review sheet hides which system wrote what, and its answers score each run correctly."""

import json

from scripts import comparison_blind as b
from scripts import comparison_harness as h


def _run(suite, digest, label, findings_for):
    results = []
    for case in suite["cases"]:
        for step in case["checkpoints"]:
            cid = case["id"] + "/" + step["id"]
            results.append({"checkpoint_id": cid, "findings": findings_for(cid), "actions": [], "cost_usd": 0.1})
    return {"label": label, "suite_sha256": digest, "command": "x", "results": results}


def test_sheet_is_blind_and_answers_score_each_run(tmp_path):
    suite, digest = h.load_suite()
    ondatrace = _run(suite, digest, "ondatrace", lambda cid: [
        {"id": "proposal:1", "summary": "New risk (medium): Vega launch at risk from the Orion slip.", "evidence_ids": ["a", "b"]},
    ] if cid == "cross_project_delay/delay" else [])
    assistant = _run(suite, digest, "assistant", lambda cid: [
        {"id": "vega", "summary": "Vega launch at risk from the Orion slip.", "evidence_ids": ["a", "b"]},
        {"id": "noise", "summary": "A finding being tracked relied on evidence that is no longer available; recheck it.", "evidence_ids": []},
    ] if cid == "cross_project_delay/delay" else [])
    paths = []
    for name, run in (("ondatrace-run1", ondatrace), ("assistant-run1", assistant)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(run))
        paths.append(str(path))

    sheet, key = b.build_sheet(suite, digest, paths, seed=7)
    page = b.render(sheet)
    assert "ondatrace" not in page.lower() and "New risk (medium)" not in page and "assistant" not in page.lower()
    [cp] = [c for c in sheet["checkpoints"] if c["id"] == "cross_project_delay/delay"]
    assert len(cp["items"]) == 2  # the same finding from both systems is judged once
    same = next(i for i in cp["items"] if i["text"].startswith("Vega"))
    recheck = next(i for i in cp["items"] if i["text"] == b.RECHECK)
    assert len(same["systems"]) == 2

    answers = {i: {"expected_id": None, "disclosure": False} for i in key["items"]}
    answers[same["id"]]["expected_id"] = "impact"
    scores, summary = b.unblind(suite, digest, key, answers)

    by_label = {s["label"]: s["score"] for s in scores.values()}
    assert by_label["ondatrace"]["caught"] == 1 and by_label["ondatrace"]["false_alarms"] == 0
    assert by_label["assistant"]["caught"] == 1 and by_label["assistant"]["false_alarms"] == 1
    assert summary["assistant"]["precision"]["mean"] == 0.5
    assert recheck["id"] in key["items"]
