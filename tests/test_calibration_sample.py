import random

from calibration_pipeline.sample import compute_dependency_depth, compute_techdebt_density, sample_fixture
from tests.fixtures.calibration_fixtures import TECHDEBT_PHRASES, build_fake_issues


def test_compute_dependency_depth_follows_chain():
    issues = build_fake_issues()
    by_id = {i["issue_id"]: i for i in issues}
    # calibration_fixtures builds a chain FAKE-4 -> FAKE-3 -> FAKE-2 -> FAKE-1 (each links to the
    # previous one) -- BFS from FAKE-4 should reach depth 3.
    depth = compute_dependency_depth(by_id["FAKE-4"], by_id)
    assert depth == 3


def test_compute_dependency_depth_no_links_is_zero():
    issues = build_fake_issues()
    by_id = {i["issue_id"]: i for i in issues}
    depth = compute_dependency_depth(by_id["FAKE-1"], by_id)
    assert depth == 0


def test_compute_techdebt_density_counts_phrase_hits():
    issue = {"comments": [{"text": f"{TECHDEBT_PHRASES[0]} here"}]}
    density = compute_techdebt_density(issue, TECHDEBT_PHRASES)
    assert density > 0


def test_compute_techdebt_density_zero_when_no_hits():
    issue = {"comments": [{"text": "all good, nothing to see"}]}
    density = compute_techdebt_density(issue, TECHDEBT_PHRASES)
    assert density == 0.0


def test_sample_is_deterministic_across_repeated_calls():
    issues = build_fake_issues()
    result_1 = sample_fixture(issues, 5, TECHDEBT_PHRASES)
    result_2 = sample_fixture(issues, 5, TECHDEBT_PHRASES)
    assert [i["issue_id"] for i in result_1] == [i["issue_id"] for i in result_2]


def test_sample_is_order_independent():
    issues = build_fake_issues()
    shuffled = list(issues)
    random.Random(42).shuffle(shuffled)

    result_original = sample_fixture(issues, 5, TECHDEBT_PHRASES)
    result_shuffled = sample_fixture(shuffled, 5, TECHDEBT_PHRASES)

    assert {i["issue_id"] for i in result_original} == {i["issue_id"] for i in result_shuffled}


def test_sample_spans_a_range_not_just_first_n():
    # The fixture is authored in ASCENDING reopened_count order -- a naive "take first N" sampler
    # would only ever return low-reopen issues. The real stratified sampler must include at least
    # one higher-reopen issue too.
    issues = build_fake_issues()
    result = sample_fixture(issues, 5, TECHDEBT_PHRASES)
    reopen_counts = {i["reopened_count"] for i in result}
    assert max(reopen_counts) >= 2  # not exclusively drawn from the low end


def test_sample_returns_everything_when_target_size_exceeds_population():
    issues = build_fake_issues()
    result = sample_fixture(issues, 1000, TECHDEBT_PHRASES)
    assert len(result) == len(issues)
    assert [i["issue_id"] for i in result] == sorted(i["issue_id"] for i in issues)
