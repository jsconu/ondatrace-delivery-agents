from pmo_agents.backlog_ba.resequencing import resequence

CONFIG = {"method": "value_effort"}


def make_item(id, created_at, pinned=False, rank=None, stale=0, customer_facing=False, **raw_dims):
    return {
        "id": id,
        "created_at": created_at,
        "pinned_override": pinned,
        "priority_rank": rank,
        "stale_cycle_count": stale,
        "priority_inputs": raw_dims,
        "customer_facing": customer_facing,
    }


def _fixture():
    return [
        make_item(1, "2026-01-01", value_score=5, effort_estimate="M", dependency_urgency=0),
        make_item(2, "2026-01-02", pinned=True, rank=2, value_score=1, effort_estimate="XL", dependency_urgency=0),
        make_item(3, "2026-01-03", value_score=4, effort_estimate="M", dependency_urgency=0),
        make_item(4, "2026-01-04", value_score=3, effort_estimate="M", dependency_urgency=0),
        make_item(5, "2026-01-05", value_score=2, effort_estimate="M", dependency_urgency=0),
    ]


def test_pinned_item_gets_its_existing_rank_and_unpinned_items_fill_the_rest():
    result = resequence(_fixture(), CONFIG)
    by_id = {i["id"]: i for i in result}
    assert by_id[2]["priority_rank"] == 2
    # unpinned items, sorted by value_score descending, fill ranks 1,3,4,5
    assert by_id[1]["priority_rank"] == 1
    assert by_id[3]["priority_rank"] == 3
    assert by_id[4]["priority_rank"] == 4
    assert by_id[5]["priority_rank"] == 5


def test_pinned_item_rank_survives_across_grooming_cycles_despite_score_churn():
    result1 = resequence(_fixture(), CONFIG)
    # scramble unpinned items' scores between cycles (simulates real-world drift)
    for item in result1:
        if item["id"] == 1:
            item["priority_inputs"]["raw"]["value_score"] = 2
        if item["id"] == 5:
            item["priority_inputs"]["raw"]["value_score"] = 5

    result2 = resequence(result1, CONFIG)
    by_id = {i["id"]: i for i in result2}

    # pinned item never moves, regardless of how much the rest of the backlog reshuffles
    assert by_id[2]["priority_rank"] == 2
    # unpinned items DID reshuffle in response to the score change
    assert by_id[1]["priority_rank"] == 5
    assert by_id[5]["priority_rank"] == 1


def test_stale_cycle_count_increments_when_rank_unchanged_resets_when_it_moves():
    result1 = resequence(_fixture(), CONFIG)
    for item in result1:
        if item["id"] == 1:
            item["priority_inputs"]["raw"]["value_score"] = 2
        if item["id"] == 5:
            item["priority_inputs"]["raw"]["value_score"] = 5
    result2 = resequence(result1, CONFIG)
    by_id = {i["id"]: i for i in result2}

    # items 3 and 4 didn't move between cycles -> stale count increments
    assert by_id[3]["stale_cycle_count"] == 1
    assert by_id[4]["stale_cycle_count"] == 1
    # items 1 and 5 DID move -> stale count resets to 0
    assert by_id[1]["stale_cycle_count"] == 0
    assert by_id[5]["stale_cycle_count"] == 0
    # the pinned item never moves, so its stale count keeps climbing every cycle it stays pinned
    assert by_id[2]["stale_cycle_count"] == 2


def test_rank_delta_sign_and_magnitude():
    result1 = resequence(_fixture(), CONFIG)
    for item in result1:
        if item["id"] == 1:
            item["priority_inputs"]["raw"]["value_score"] = 2
        if item["id"] == 5:
            item["priority_inputs"]["raw"]["value_score"] = 5
    result2 = resequence(result1, CONFIG)
    by_id = {i["id"]: i for i in result2}

    assert by_id[1]["rank_delta"] == -4  # moved from rank 1 to rank 5 (dropped)
    assert by_id[5]["rank_delta"] == 4   # moved from rank 5 to rank 1 (rose)
    assert by_id[2]["rank_delta"] == 0   # pinned, no change


def test_customer_facing_item_can_outrank_a_higher_value_score_item():
    # item 2 has a much higher value_score (5 vs 2), but item 1 is customer_facing -- the 1.5x
    # boost (2 * 1.5 = 3) still isn't enough to beat item 2's plain 5 outright, so use a config
    # multiplier strong enough to actually flip the ranking, proving the boost genuinely affects
    # re-ranking, not just the raw score in isolation.
    items = [
        make_item(1, "2026-01-01", value_score=2, effort_estimate="M", dependency_urgency=0, customer_facing=True),
        make_item(2, "2026-01-02", value_score=5, effort_estimate="M", dependency_urgency=0),
    ]
    config = {"method": "value_effort", "customer_facing_multiplier": 3.0}
    result = resequence(items, config)
    by_id = {i["id"]: i for i in result}
    assert by_id[1]["priority_rank"] == 1
    assert by_id[2]["priority_rank"] == 2


def test_never_before_ranked_pinned_item_competes_for_a_slot_once():
    items = _fixture()
    # item 3, pinned but never ranked before (rank=None)
    items[2]["pinned_override"] = True
    result = resequence(items, CONFIG)
    by_id = {i["id"]: i for i in result}
    # it competed normally this pass (value_score=4, second-highest among competing items) and
    # landed rank 3 (the free slots are [1,3,4,5] since item 2 already occupies rank 2)
    assert by_id[3]["priority_rank"] == 3
