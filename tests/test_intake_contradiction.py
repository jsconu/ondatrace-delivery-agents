from pmo_agents.intake.contradiction import detect_contradiction

TEXT_ENTRY = {"type": "text"}
LIST_ENTRY = {"type": "list"}


def test_budget_ranges_that_overlap_are_not_a_contradiction():
    result = detect_contradiction("budget_estimate", "$100k-150k", "$120k", TEXT_ENTRY)
    assert result is None


def test_budget_ranges_that_do_not_overlap_are_a_contradiction():
    result = detect_contradiction("budget_estimate", "$100k-150k", "$400k", TEXT_ENTRY)
    assert result is not None
    assert result.field == "budget_estimate"


def test_sponsor_name_case_whitespace_refinement_is_not_a_contradiction():
    result = detect_contradiction("sponsor", "jane doe", "Jane Doe", TEXT_ENTRY)
    assert result is None


def test_sponsor_name_change_is_a_contradiction():
    result = detect_contradiction("sponsor", "Jane Doe", "John Smith", TEXT_ENTRY)
    assert result is not None
    assert result.field == "sponsor"


def test_list_fields_never_flagged_by_this_deterministic_layer():
    result = detect_contradiction("scope_in", "Homepage redesign", "Checkout flow redesign", LIST_ENTRY)
    assert result is None


def test_no_prior_value_means_no_contradiction():
    result = detect_contradiction("sponsor", None, "Jane Doe", TEXT_ENTRY)
    assert result is None


def test_problem_statement_rewording_is_never_flagged():
    # problem_statement is free prose and is expected to be naturally reworded/elaborated
    # between turns; this deterministic layer must never treat that as a contradiction.
    result = detect_contradiction(
        "problem_statement",
        "Old site is slow",
        "Old site is slow and hard to navigate on mobile",
        TEXT_ENTRY,
    )
    assert result is None
