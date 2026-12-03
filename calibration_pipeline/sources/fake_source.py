"""Scriptable, in-memory fetcher standing in for a real one -- proves fetch->gate->normalize->
redact->sample->report end-to-end with zero network access, exactly as
src/pmo_agents/connectors/fake_adapter.py's FakePPMConnector proves PPMConnector without real API
access. Raw shape is deliberately Jira-flavored (key/created/resolved/reopen_count/comment_list/
label_list/links), NOT already the pipeline's common schema, so normalize.py has real field-
renaming work to prove rather than an identity mapping.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from calibration_pipeline.sources.base import FetchResult


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


# A small bundled demo dataset so the CLI is runnable out of the box without hand-typing JSON.
# Tests use their own richer dataset (tests/fixtures/calibration_fixtures.py::build_fake_issues),
# matching connector_fixtures.py's "reuse the real function, seed real data" norm.
DEMO_ISSUES: list[dict] = [
    {
        "key": "DEMO-1",
        "created": "2026-01-05T10:00:00",
        "resolved": "2026-01-20T15:30:00",
        "reopen_count": 0,
        "comment_list": [
            {"author": "alice.wong@example-corp.test", "text": "Looks good, shipping.",
             "created_at": "2026-01-19T09:00:00"},
        ],
        "label_list": ["backend"],
        "links": [],
    },
    {
        "key": "DEMO-2",
        "created": "2026-01-06T11:00:00",
        "resolved": None,
        "reopen_count": 1,
        "comment_list": [
            {"author": "bob.chen@example-corp.test",
             "text": "quick hack for now, will need to revisit this properly",
             "created_at": "2026-01-07T09:00:00"},
        ],
        "label_list": ["frontend", "urgent"],
        "links": ["DEMO-1"],
    },
    {
        "key": "DEMO-3",
        "created": "2026-01-08T12:00:00",
        "resolved": "2026-02-01T10:00:00",
        "reopen_count": 3,
        "comment_list": [
            {"author": "carol.diaz@example-corp.test", "text": "This is a temporary fix, band-aid fix really",
             "created_at": "2026-01-10T09:00:00"},
            {"author": "bob.chen@example-corp.test", "text": "another workaround for now applied here",
             "created_at": "2026-01-12T09:00:00"},
        ],
        "label_list": ["backend"],
        "links": ["DEMO-2"],
    },
]


class FakeSource:
    def __init__(self, scripted_issues: list[dict] | None = None, source_name: str = "fake_source"):
        self.scripted_issues = scripted_issues if scripted_issues is not None else DEMO_ISSUES
        self.source_name = source_name

    def fetch(self, dest_dir: Path) -> FetchResult:
        dest_dir.mkdir(parents=True, exist_ok=True)
        raw_path = dest_dir / "issues.json"
        raw_path.write_text(
            json.dumps(self.scripted_issues, default=_json_default, indent=2), encoding="utf-8",
        )
        return FetchResult(
            source_name=self.source_name, raw_dir=dest_dir,
            record_count=len(self.scripted_issues), fetched_at=datetime.now(),
        )
