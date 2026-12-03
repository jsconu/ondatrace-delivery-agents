from pmo_agents.intake.charter import (
    CharterState,
    FieldValue,
    ListItem,
    Stakeholder,
    validate_for_finalization,
)


def test_missing_required_scalar_blocks_finalization():
    state = CharterState(
        project_name=FieldValue(value="Website Revamp", confidence="confirmed"),
        sponsor=FieldValue(),  # never asked/answered
        problem_statement=FieldValue(value="Old site is slow", confidence="confirmed"),
        objectives=[ListItem(text="Improve load time")],
        success_criteria=[ListItem(text="Page load under 2s")],
        scope_in=[ListItem(text="Homepage redesign")],
    )
    open_questions = validate_for_finalization(state)
    fields = {q.field for q in open_questions}
    assert "sponsor" in fields


def test_explicitly_unconfirmed_scalar_does_not_block_finalization():
    state = CharterState(
        project_name=FieldValue(value="Website Revamp", confidence="confirmed"),
        sponsor=FieldValue(value=None, confidence="unconfirmed"),
        problem_statement=FieldValue(value="Old site is slow", confidence="confirmed"),
        objectives=[ListItem(text="Improve load time")],
        success_criteria=[ListItem(text="Page load under 2s")],
        scope_in=[ListItem(text="Homepage redesign")],
    )
    open_questions = validate_for_finalization(state)
    assert open_questions == []


def test_empty_required_list_blocks_finalization():
    state = CharterState(
        project_name=FieldValue(value="Website Revamp", confidence="confirmed"),
        sponsor=FieldValue(value="Jane Doe", confidence="confirmed"),
        problem_statement=FieldValue(value="Old site is slow", confidence="confirmed"),
        objectives=[],
        success_criteria=[ListItem(text="Page load under 2s")],
        scope_in=[ListItem(text="Homepage redesign")],
    )
    open_questions = validate_for_finalization(state)
    fields = {q.field for q in open_questions}
    assert "objectives" in fields


def test_fully_resolved_charter_has_no_open_questions():
    state = CharterState(
        project_name=FieldValue(value="Website Revamp", confidence="confirmed"),
        sponsor=FieldValue(value="Jane Doe", confidence="confirmed"),
        problem_statement=FieldValue(value="Old site is slow", confidence="confirmed"),
        objectives=[ListItem(text="Improve load time")],
        success_criteria=[ListItem(text="Page load under 2s")],
        scope_in=[ListItem(text="Homepage redesign")],
        budget_estimate=FieldValue(value=None, confidence="unconfirmed"),
    )
    assert validate_for_finalization(state) == []


def test_stakeholder_is_customer_contact_defaults_false_and_round_trips():
    default_stakeholder = Stakeholder(name="Bob", role="Engineer")
    assert default_stakeholder.is_customer_contact is False

    flagged_stakeholder = Stakeholder(name="Alice", role="Account Manager", is_customer_contact=True)
    assert flagged_stakeholder.is_customer_contact is True


def test_stakeholder_influence_level_defaults_none_and_round_trips():
    default_stakeholder = Stakeholder(name="Bob", role="Engineer")
    assert default_stakeholder.influence_level is None

    high_influence_stakeholder = Stakeholder(name="Alice", role="VP Sales", influence_level="high")
    assert high_influence_stakeholder.influence_level == "high"
