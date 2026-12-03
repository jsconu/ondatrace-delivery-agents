from pmo_agents.backlog_ba.scoring import score_priority

FIXTURE_ITEMS = [
    {"effort_estimate": "S", "value_score": 5, "dependency_urgency": 4, "time_criticality": 5,
     "risk_reduction_opportunity_enablement": 2},
    {"effort_estimate": "XL", "value_score": 2, "dependency_urgency": 1, "time_criticality": 1,
     "risk_reduction_opportunity_enablement": 1},
    {"effort_estimate": "M", "value_score": 4, "dependency_urgency": 1, "time_criticality": 4,
     "risk_reduction_opportunity_enablement": 4},
]


def test_value_effort_and_wsjf_give_different_scores_on_same_input():
    ve_score, _ = score_priority(FIXTURE_ITEMS[0], {"method": "value_effort"})
    wsjf_score, _ = score_priority(FIXTURE_ITEMS[0], {"method": "wsjf"})
    assert ve_score != wsjf_score


def test_config_method_change_can_change_relative_ranking():
    # high_dep_urgency scores high under value_effort (which weighs dependency_urgency) but only
    # average under WSJF (which ignores it entirely); high_time_crit is the mirror image. Their
    # relative order must flip between the two methods.
    high_dep_urgency = {"effort_estimate": "M", "value_score": 3, "dependency_urgency": 5,
                         "time_criticality": 1, "risk_reduction_opportunity_enablement": 1}
    high_time_crit = {"effort_estimate": "M", "value_score": 3, "dependency_urgency": 1,
                       "time_criticality": 5, "risk_reduction_opportunity_enablement": 5}

    ve_dep, ve_time = (score_priority(i, {"method": "value_effort"})[0]
                        for i in (high_dep_urgency, high_time_crit))
    wsjf_dep, wsjf_time = (score_priority(i, {"method": "wsjf"})[0]
                            for i in (high_dep_urgency, high_time_crit))

    assert ve_dep > ve_time
    assert wsjf_time > wsjf_dep


def test_priority_inputs_trace_every_number_used_value_effort():
    score, inputs = score_priority(FIXTURE_ITEMS[0], {"method": "value_effort"})
    expected = (inputs["value_score"] + inputs["weights"]["dependency_urgency_weight"] * inputs["dependency_urgency"]) / inputs["effort_numeric"]
    assert score == expected


def test_priority_inputs_trace_every_number_used_wsjf():
    score, inputs = score_priority(FIXTURE_ITEMS[0], {"method": "wsjf"})
    assert score == inputs["cost_of_delay"] / inputs["effort_numeric"]


def test_missing_dimensions_use_documented_neutral_defaults_not_crash():
    score, inputs = score_priority({"effort_estimate": "M"}, {"method": "wsjf"})
    assert inputs["value_score"] == 3
    assert inputs["time_criticality"] == 1
    assert inputs["risk_reduction_opportunity_enablement"] == 1
    assert score > 0


def test_unestimated_effort_sorts_low_not_crash():
    score, inputs = score_priority({"effort_estimate": "unestimated", "value_score": 5}, {"method": "value_effort"})
    assert inputs["effort_numeric"] == 8  # treated as costly as XL
    assert score > 0


def test_custom_effort_weights_override_defaults():
    config = {"method": "value_effort", "effort_weights": {"S": 100}}
    _, inputs = score_priority({"effort_estimate": "S", "value_score": 5}, config)
    assert inputs["effort_numeric"] == 100


def test_customer_facing_boosts_score_value_effort():
    base_item = {"effort_estimate": "M", "value_score": 3, "dependency_urgency": 1}
    plain_score, _ = score_priority(base_item, {"method": "value_effort"})
    boosted_score, inputs = score_priority({**base_item, "customer_facing": True}, {"method": "value_effort"})
    assert boosted_score > plain_score
    assert boosted_score == plain_score * 1.5
    assert inputs["customer_facing"] is True
    assert inputs["customer_facing_multiplier"] == 1.5


def test_customer_facing_boosts_score_wsjf():
    base_item = {"effort_estimate": "M", "value_score": 3, "time_criticality": 2,
                 "risk_reduction_opportunity_enablement": 2}
    plain_score, _ = score_priority(base_item, {"method": "wsjf"})
    boosted_score, inputs = score_priority({**base_item, "customer_facing": True}, {"method": "wsjf"})
    assert boosted_score > plain_score
    assert boosted_score == plain_score * 1.5
    assert inputs["customer_facing"] is True


def test_customer_facing_absent_or_false_does_not_change_score():
    base_item = {"effort_estimate": "M", "value_score": 3}
    score_absent, inputs_absent = score_priority(base_item, {"method": "value_effort"})
    score_false, inputs_false = score_priority({**base_item, "customer_facing": False}, {"method": "value_effort"})
    assert score_absent == score_false
    assert inputs_absent["customer_facing"] is False
    assert inputs_absent["customer_facing_multiplier"] == 1.0
    assert inputs_false["customer_facing_multiplier"] == 1.0


def test_custom_customer_facing_multiplier_changes_the_boost():
    base_item = {"effort_estimate": "M", "value_score": 3, "customer_facing": True}
    default_score, _ = score_priority(base_item, {"method": "value_effort"})
    custom_score, inputs = score_priority(
        base_item, {"method": "value_effort", "customer_facing_multiplier": 3.0}
    )
    assert custom_score > default_score
    assert inputs["customer_facing_multiplier"] == 3.0
