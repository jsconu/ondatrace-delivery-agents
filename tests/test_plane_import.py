"""Check the file boundary with fictional Plane work items."""
import csv
import io
import json
import unittest
from datetime import date

from pmo_agents.project_import.mapping import apply_mapping
from pmo_agents.project_import.parsers import MAX_ROWS, TooManyRowsError, parse_upload
from pmo_agents.project_import.plane import InvalidPlaneExport
from pmo_agents.project_import.profiles import KNOWN_PROFILES, detect_profile


ROW = {
    "project_identifier": "PLAN", "identifier": "PLAN-9", "name": "Review, revise",
    "state_name": "In Progress", "parent": "PLAN-3", "start_date": None,
    "target_date": "2027-01-22", "estimate": 5, "assignees": ["Alex", "Morgan"],
    "comments": [{"comment": "omitted"}], "subscribers": ["omitted"],
}


class PlaneImport(unittest.TestCase):
    def test_same_preview_and_mapping(self):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([k.replace("_", " ").title() for k in ROW])
        writer.writerow([json.dumps(v) if isinstance(v, list) else v for v in ROW.values()])
        headers, rows = parse_upload("items.JSON", json.dumps([ROW]).encode("utf-8-sig"))
        self.assertEqual((headers, rows), parse_upload("items.csv", buf.getvalue().encode()))
        self.assertNotIn("omitted", json.dumps(rows))
        self.assertEqual(detect_profile(headers), "plane")
        profile = KNOWN_PROFILES["plane"]
        task, = apply_mapping(rows, profile["waterfall"], "waterfall")
        self.assertEqual(task["due_date"], date(2027, 1, 22))
        self.assertEqual(task["owner"], "Alex, Morgan")
        self.assertEqual(task["parent_id"], "PLAN-3")
        self.assertEqual(task["status"], "in_progress")
        story, = apply_mapping(rows, profile["agile"], "agile")
        self.assertEqual(story["external_id"], "PLAN-9")
        self.assertEqual(story["effort_estimate"], "5")

    def test_invalid_export(self):
        for data in ({"results": [ROW]}, [ROW, ROW], [ROW, dict(ROW, identifier="X-1", project_identifier="X")],
                     [dict(ROW, target_date="tomorrow")], [dict(ROW, name="")], [dict(ROW, assignees=[{}])]):
            with self.subTest(data=data), self.assertRaises(InvalidPlaneExport):
                parse_upload("items.json", json.dumps(data).encode())
        with self.assertRaises(TooManyRowsError):
            parse_upload("items.json", json.dumps([{}] * (MAX_ROWS + 1)).encode())

    def test_manual_csv_unchanged(self):
        headers, rows = parse_upload("other.csv", b"Identifier,Name,Notes\n1,Check,Keep this\n")
        self.assertIsNone(detect_profile(headers))
        self.assertEqual(rows[0]["Notes"], "Keep this")
