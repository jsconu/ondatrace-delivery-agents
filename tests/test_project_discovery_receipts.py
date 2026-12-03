"""Per-user detected-project notification identities and read receipts."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import MagicMock

from pmo_agents.project_discovery_receipts import identity, evidence_version, annotate, acknowledge


def candidate(ids, name="Portal Redesign", candidate_id="one"):
    return {"id": candidate_id, "working_name": name, "source_message_ids": ids,
            "likely_project_id": None}


class ProjectDiscoveryReceiptsTests(TestCase):
    def test_rebuilt_candidate_with_new_uuid_does_not_realert(self):
        first = candidate(["source-2", "source-1"])
        rebuilt = candidate(["source-1", "source-2"], candidate_id="different-db-row")
        self.assertEqual(identity(first), identity(rebuilt))
        self.assertEqual(evidence_version(first), evidence_version(rebuilt))

    def test_new_evidence_changes_version_without_changing_identity(self):
        old = candidate(["source-1"])
        new = candidate(["source-1", "source-2"])
        self.assertEqual(identity(old), identity(new))
        self.assertNotEqual(evidence_version(old), evidence_version(new))

    def test_new_user_receipt_does_not_affect_other_user(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = []
        item = candidate(["source-1"])
        result = annotate(conn, "org-a", "person-a", [item])
        self.assertTrue(result[0]["is_new_detection"])
        self.assertNotIn("is_new_detection", item)

    def test_same_version_is_not_new(self):
        item = candidate(["source-1"])
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [{
            "candidate_key": identity(item), "evidence_hash": evidence_version(item),
            "remind_after": None,
        }]
        self.assertFalse(annotate(conn, "org-a", "person-a", [item])[0]["is_new_detection"])

    def test_changed_version_realerts(self):
        item = candidate(["source-1", "source-2"])
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [{
            "candidate_key": identity(item),
            "evidence_hash": evidence_version(candidate(["source-1"])),
            "remind_after": None,
        }]
        self.assertTrue(annotate(conn, "org-a", "person-a", [item])[0]["is_new_detection"])

    def test_remind_blocks_new_evidence_until_due(self):
        item = candidate(["source-1", "source-2"])
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [{
            "candidate_key": identity(item),
            "evidence_hash": evidence_version(candidate(["source-1"])),
            "remind_after": datetime.now(timezone.utc) + timedelta(days=3),
        }]
        self.assertFalse(annotate(conn, "org-a", "person-a", [item])[0]["is_new_detection"])

    def test_remind_flags_again_once_due_even_when_nothing_changed(self):
        item = candidate(["source-1"])
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [{
            "candidate_key": identity(item),
            "evidence_hash": evidence_version(item),
            "remind_after": datetime.now(timezone.utc) - timedelta(minutes=1),
        }]
        self.assertTrue(annotate(conn, "org-a", "person-a", [item])[0]["is_new_detection"])

    def test_acknowledge_uses_server_computed_values(self):
        item = candidate(["source-1"])
        conn = MagicMock()
        acknowledge(conn, "org-a", "person-a", item)
        query, params = conn.execute.call_args.args
        self.assertIn("ON CONFLICT", query)
        self.assertEqual(params[2], identity(item))
        self.assertEqual(params[3], evidence_version(item))
        self.assertIsNone(params[4])

    def test_receipt_does_not_mutate_project_status(self):
        conn = MagicMock()
        acknowledge(conn, "org-a", "person-a", candidate(["source-1"]), remind=True)
        sql = conn.execute.call_args.args[0].lower()
        self.assertNotIn("update projects", sql)
        self.assertIn("project_discovery_review_receipts", sql)
