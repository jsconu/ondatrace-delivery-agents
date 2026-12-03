from pmo_agents.similarity import find_candidates, similarity_score

EXISTING_ITEMS = [
    {"id": "a1", "title": "Add export to CSV", "description": "Let users export their report data as CSV"},
    {"id": "a2", "title": "Dark mode toggle", "description": "Add a dark mode setting in preferences"},
    {"id": "a3", "title": "Export report as CSV file", "description": "Users want to download their reports in CSV format"},
]


def test_near_duplicate_phrasing_scores_above_threshold():
    scores = similarity_score("Export data to CSV", "Add export to CSV")
    assert scores["combined"] >= 0.35


def test_unrelated_text_scores_below_threshold():
    scores = similarity_score("Export data to CSV", "Dark mode toggle")
    assert scores["combined"] < 0.35


def test_find_candidates_surfaces_near_duplicates_sorted_by_score():
    candidates = find_candidates("Can we export reports to CSV?", EXISTING_ITEMS)
    ids = [c["backlog_item_id"] for c in candidates]
    assert "a1" in ids
    assert "a3" in ids
    assert "a2" not in ids
    # sorted descending by combined score
    assert candidates == sorted(candidates, key=lambda c: -c["combined"])


def test_find_candidates_respects_limit():
    candidates = find_candidates("Can we export reports to CSV?", EXISTING_ITEMS, limit=1)
    assert len(candidates) == 1


def test_find_candidates_empty_when_nothing_similar():
    candidates = find_candidates("Add SSO login support", EXISTING_ITEMS)
    assert candidates == []
