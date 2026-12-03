from pmo_agents.coaching import tools as coaching_tools
from pmo_agents.coaching.agent import CoachingResult
from pmo_agents.coaching.tips import GENERAL_TIPS, tips_for_items
from pmo_agents.portfolio_intelligence.people_side import people_side


def _user(conn, email):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])


def _review(conn, org_id, user_id, category, try_instead):
    result = CoachingResult("meeting", "Steering", "Morgan", moments=[
        {"category": category, "kind": "worked", "quote": "q1", "context": None, "note": "n", "try_instead": "keep", "at": None},
        {"category": category, "kind": "try", "quote": "q2", "context": None, "note": "n", "try_instead": try_instead, "at": None},
    ])
    return coaching_tools.save_review(conn, org_id, user_id, result)


def test_people_side_covers_every_kind_and_is_labelled_inference():
    kinds = ["contradiction", "cross_project_impact", "decision_needed", "decision_outcome", "proposed_change"]
    for kind in kinds:
        lines = people_side({"kind": kind, "projects": [{"name": "API"}, {"name": "Launch"}], "proposal": {}})
        assert lines and all(basis == "inference" for _, basis in lines)
    cross = people_side({"kind": "cross_project_impact", "projects": [{"name": "API"}, {"name": "Launch"}]})
    assert "Launch team" in cross[0][0]
    dated = people_side({"kind": "proposed_change", "proposal": {"field_name": "target_completion_date"}})
    assert "new one and the reason" in dated[0][0]


def test_tip_is_the_persons_own_latest_try_advice(pg_conn, org_id):
    me = _user(pg_conn, "me@example.com")
    review_id = _review(pg_conn, org_id, me, "decisions", "Leo, can you tell Nina by Thursday?")
    item = {"kind": "contradiction"}

    tips_for_items(pg_conn, org_id, me, [item])

    tip = item["coaching_tip"]
    assert tip["personal"] and tip["text"] == "Leo, can you tell Nina by Thursday?"
    assert tip["href"] == f"/orgs/{org_id}/coaching/{review_id}#moment-1"


def test_someone_elses_coaching_never_becomes_your_tip(pg_conn, org_id):
    me, them = _user(pg_conn, "me@example.com"), _user(pg_conn, "them@example.com")
    _review(pg_conn, org_id, them, "alignment", "Their private advice.")
    item = {"kind": "cross_project_impact"}

    tips_for_items(pg_conn, org_id, me, [item])

    assert item["coaching_tip"] == {
        "text": GENERAL_TIPS["alignment"], "personal": False,
        "category_name": "Keeping stakeholders aligned", "href": f"/orgs/{org_id}/coaching",
    }


def test_kinds_without_a_category_get_no_tip(pg_conn, org_id):
    item = {"kind": "something_else"}
    tips_for_items(pg_conn, org_id, _user(pg_conn, "me@example.com"), [item])
    assert "coaching_tip" not in item
