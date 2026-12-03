from pmo_agents.connectors.status_mapping import map_external_status


def test_recognized_status_maps_to_local_vocabulary():
    mapping = {"To Do": "not_started", "In Progress": "in_progress", "Done": "done"}
    local_status, was_recognized = map_external_status("Done", mapping)
    assert local_status == "done"
    assert was_recognized is True


def test_unrecognized_status_passes_through_verbatim():
    mapping = {"To Do": "not_started"}
    local_status, was_recognized = map_external_status("In Review", mapping)
    assert local_status == "In Review"
    assert was_recognized is False


def test_empty_mapping_passes_everything_through():
    local_status, was_recognized = map_external_status("Whatever", {})
    assert local_status == "Whatever"
    assert was_recognized is False
