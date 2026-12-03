"""Route-level access regressions for detected-project review receipts."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from webapp.routes.discovery import acknowledge_detected_project


def test_hidden_candidate_cannot_be_acknowledged():
    conn = MagicMock()
    with patch("webapp.routes.discovery.can_review_candidate", return_value=False):
        with pytest.raises(HTTPException) as error:
            acknowledge_detected_project(
                org_id="org-a", candidate_id="foreign-candidate", action="reviewed",
                user={"id": "member-a"}, conn=conn,
            )
    assert error.value.status_code == 404
    conn.execute.assert_not_called()


def test_invalid_action_rejected_without_data_access():
    conn = MagicMock()
    with pytest.raises(HTTPException) as error:
        acknowledge_detected_project(
            org_id="org-a", candidate_id="candidate", action="delete",
            user={"id": "member-a"}, conn=conn,
        )
    assert error.value.status_code == 400
    conn.execute.assert_not_called()


def test_candidate_that_is_no_longer_proposed_cannot_be_acknowledged():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    with patch("webapp.routes.discovery.can_review_candidate", return_value=True):
        with pytest.raises(HTTPException) as error:
            acknowledge_detected_project(
                org_id="org-a", candidate_id="candidate", action="remind",
                user={"id": "member-a"}, conn=conn,
            )
    assert error.value.status_code == 404


def test_authorized_review_uses_signed_in_member_not_client_identity():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {
        "id": "candidate", "working_name": "Portal Update",
        "source_message_ids": ["message-a"],
    }
    with patch("webapp.routes.discovery.can_review_candidate", return_value=True), patch(
        "pmo_agents.project_discovery_receipts.acknowledge"
    ) as record:
        response = acknowledge_detected_project(
            org_id="org-a", candidate_id="candidate", action="remind",
            user={"id": "member-a"}, conn=conn,
        )
    assert response.status_code == 303
    assert record.call_args.args[1:3] == ("org-a", "member-a")
    assert record.call_args.kwargs == {"remind": True}
