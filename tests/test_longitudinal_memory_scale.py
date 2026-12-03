from scripts import longitudinal_memory_scale as scale


def test_plan_summary_reports_indexes_and_buffers():
    plan = {
        "Planning Time": 1.25,
        "Execution Time": 4.5,
        "Plan": {
            "Node Type": "Limit",
            "Actual Rows": 250,
            "Shared Hit Blocks": 2,
            "Plans": [
                {
                    "Node Type": "Index Scan",
                    "Index Name": "longitudinal_approved_history_idx",
                    "Shared Hit Blocks": 11,
                    "Shared Read Blocks": 3,
                }
            ],
        },
    }

    summary = scale._plan_summary(plan)

    assert summary["execution_ms"] == 4.5
    assert summary["indexes"] == ["longitudinal_approved_history_idx"]
    assert summary["node_types"] == ["Index Scan", "Limit"]
    assert summary["shared_hit_blocks"] == 13
    assert summary["shared_read_blocks"] == 3


def test_invalid_scale_arguments_fail_before_connecting(monkeypatch):
    monkeypatch.setattr(scale, "_connect", lambda: (_ for _ in ()).throw(AssertionError("connected")))
    for kwargs in (
        {"rows": 99, "years": 3, "repeat": 1},
        {"rows": 100, "years": 0, "repeat": 1},
        {"rows": 100, "years": 1, "repeat": 0},
    ):
        try:
            scale.run(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid diagnostic arguments should fail")
