from datetime import date, datetime

from pmo_agents.connectors.fake_adapter import FakeCommsConnector, FakePPMConnector


def test_fake_ppm_connector_returns_scripted_tasks():
    config = {
        "scripted_tasks": [
            {"external_id": "T-1", "title": "Build widget", "owner": "Jane", "status": "In Progress",
             "due_date": date(2026, 9, 1)},
            {"external_id": "T-2", "title": "Ship widget", "owner": None, "status": "To Do"},
        ]
    }
    adapter = FakePPMConnector(config, {})
    tasks = adapter.pull_tasks(since=None)

    assert len(tasks) == 2
    assert tasks[0].external_id == "T-1"
    assert tasks[0].title == "Build widget"
    assert tasks[0].owner == "Jane"
    assert tasks[0].status == "In Progress"
    assert tasks[0].due_date == date(2026, 9, 1)
    assert tasks[1].owner is None
    assert tasks[1].due_date is None


def test_fake_comms_connector_returns_scripted_comms():
    config = {
        "scripted_comms": [
            {"external_id": "M-1", "author": "Jane", "body": "Standup update",
             "occurred_at": datetime(2026, 8, 1, 9, 0)},
        ]
    }
    adapter = FakeCommsConnector(config, {})
    comms = adapter.pull_comms(since=None)

    assert len(comms) == 1
    assert comms[0].external_id == "M-1"
    assert comms[0].body == "Standup update"


def test_fake_comms_connector_records_sent_messages():
    adapter = FakeCommsConnector({}, {})
    result = adapter.send_message("#team-updates", "Status is on track.")

    assert result.external_message_id == "fake-msg-1"
    assert adapter.sent_messages == [{"channel": "#team-updates", "text": "Status is on track."}]

    second = adapter.send_message("#team-updates", "Another message.")
    assert second.external_message_id == "fake-msg-2"
    assert len(adapter.sent_messages) == 2
