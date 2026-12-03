from pmo_agents.intake.progress import estimate_progress

TREE = {
    "sections": [
        {"name": "basics", "questions": [
            {"field": "project_name", "type": "text"},
            {"field": "sponsor", "type": "text"},
        ]},
        {"name": "scope", "questions": [
            {"field": "objectives", "type": "list"},
            {"field": "scope_out", "type": "list"},
        ]},
    ]
}


def test_zero_answered_is_zero_percent():
    result = estimate_progress({}, TREE)
    assert result == {
        "answered_fields": 0, "total_fields": 4,
        "percent_complete": 0, "questions_remaining_estimate": 4,
    }


def test_partial_answers_round_correctly():
    extracted_state = {
        "project_name": {"value": "Ops Dashboard", "confidence": "confirmed"},
    }
    result = estimate_progress(extracted_state, TREE)
    assert result["answered_fields"] == 1
    assert result["total_fields"] == 4
    assert result["percent_complete"] == 25
    assert result["questions_remaining_estimate"] == 3


def test_explicitly_unconfirmed_field_still_counts_as_answered():
    """Matches finalize_charter's own completion definition: a null value with an explicit
    'unconfirmed' confidence is a real decision, not a gap."""
    extracted_state = {
        "project_name": {"value": None, "confidence": "unconfirmed"},
    }
    result = estimate_progress(extracted_state, TREE)
    assert result["answered_fields"] == 1


def test_list_field_with_empty_items_still_counts_as_answered():
    extracted_state = {"objectives": {"items": []}}
    result = estimate_progress(extracted_state, TREE)
    assert result["answered_fields"] == 1


def test_all_answered_is_one_hundred_percent():
    extracted_state = {
        "project_name": {"value": "X", "confidence": "confirmed"},
        "sponsor": {"value": "Y", "confidence": "confirmed"},
        "objectives": {"items": [{"text": "Z", "confidence": "confirmed"}]},
        "scope_out": {"items": []},
    }
    result = estimate_progress(extracted_state, TREE)
    assert result["percent_complete"] == 100
    assert result["questions_remaining_estimate"] == 0


def test_smaller_org_customized_tree_changes_the_denominator():
    small_tree = {"sections": [{"name": "basics", "questions": [{"field": "project_name", "type": "text"}]}]}
    result = estimate_progress({}, small_tree)
    assert result["total_fields"] == 1
    assert result["questions_remaining_estimate"] == 1


def test_empty_tree_never_divides_by_zero():
    result = estimate_progress({}, {"sections": []})
    assert result == {
        "answered_fields": 0, "total_fields": 0,
        "percent_complete": 0, "questions_remaining_estimate": 0,
    }
