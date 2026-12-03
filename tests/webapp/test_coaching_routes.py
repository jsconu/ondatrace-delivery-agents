import pytest

from pmo_agents.coaching import tools
from pmo_agents.coaching.agent import CoachingResult
from tests.fixtures.personas import FakeLLMClient, tool_call_result
from webapp.deps import get_llm_client
from webapp.main import app

TRANSCRIPT = (
    "Leo Park: I'll let them know.\n"
    "Morgan Reyes: Great, sounds like we're aligned. Let's keep moving."
)


@pytest.fixture()
def scripted_llm():
    def script(calls):
        app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient([tool_call_result(calls)])
    yield script
    app.dependency_overrides.pop(get_llm_client, None)


def _good_review(script):
    script([
        ("1", "add_moment", {"category": "decisions", "kind": "try", "quote": "sounds like we're aligned",
                             "context": "I'll let them know.", "note": "No owner or date.",
                             "try_instead": "Leo, can you tell Nina by Thursday?"}),
        ("2", "rate_category", {"category": "decisions", "score": 2, "reason": "Closed without an owner."}),
        ("3", "finish_review", {"summary": "Loose close on a date change.", "focus": "Close with an owner and a date."}),
    ])


def _post(client, **overrides):
    data = {"source_type": "meeting", "title": "Steering", "text": TRANSCRIPT,
            "speaker_name": "Morgan Reyes", "recorded_with_consent": "yes", **overrides}
    return client.post(f"/orgs/{client.org_id}/coaching", data=data, follow_redirects=False)


@pytest.fixture()
def owner(client, org_id):
    client.org_id = org_id
    return client


def test_coaching_page_explains_it_is_private(owner, org_id):
    resp = owner.get(f"/orgs/{org_id}/coaching")
    assert resp.status_code == 200
    assert "Only you see this." in resp.text
    assert f'href="/orgs/{org_id}/coaching"' in resp.text      # in the rail


def test_a_review_is_created_and_shown_with_its_quotes(owner, org_id, scripted_llm):
    _good_review(scripted_llm)
    resp = _post(owner)
    assert resp.status_code == 303
    page = owner.get(resp.headers["location"])
    assert page.status_code == 200
    assert "sounds like we&#39;re aligned" in page.text
    assert "Leo, can you tell Nina by Thursday?" in page.text
    assert "2 of 5 · Developing" in page.text
    home = owner.get(f"/orgs/{org_id}/coaching")
    assert "Steering" in home.text and "Not rated yet" in home.text


def test_the_pasted_text_is_not_stored(owner, pg_conn, org_id, scripted_llm):
    _good_review(scripted_llm)
    _post(owner)
    row = pg_conn.execute("SELECT * FROM coaching_reviews WHERE org_id = %s", (org_id,)).fetchone()
    assert "Let's keep moving" not in str(dict(row))


def test_meetings_need_recording_consent_and_keep_what_was_pasted(owner, scripted_llm):
    resp = _post(owner, recorded_with_consent="")
    assert resp.status_code == 422 and "knew it was being recorded" in resp.text
    assert "Let&#39;s keep moving." in resp.text and 'value="Morgan Reyes"' in resp.text


def test_input_problems_come_back_as_a_message_with_the_text_kept(owner, scripted_llm):
    resp = _post(owner, speaker_name="Dana")
    assert resp.status_code == 422 and "Couldn&#39;t find" in resp.text
    assert "Let&#39;s keep moving." in resp.text


def test_nobody_else_can_see_or_delete_someones_coaching(owner, pg_conn, org_id, member_user):
    """Coaching belongs to one person. The signed-in user here is an org Owner, and still can't open
    or delete a plain member's review."""
    result = CoachingResult("email", "Member's private email", None,
                            moments=[{"category": "clarity", "kind": "try", "quote": "q", "context": None,
                                      "note": "n", "try_instead": "t", "at": None}])
    review_id = tools.save_review(pg_conn, org_id, str(member_user["id"]), result)
    url = f"/orgs/{org_id}/coaching/{review_id}"

    assert owner.get(url).status_code == 404
    assert owner.post(url + "/delete").status_code == 404
    assert "Member&#39;s private email" not in owner.get(f"/orgs/{org_id}/coaching").text
    assert tools.fetch_review(pg_conn, org_id, str(member_user["id"]), review_id) is not None


def test_owner_can_delete_their_review(owner, scripted_llm):
    _good_review(scripted_llm)
    review_url = _post(owner).headers["location"]
    assert owner.post(review_url + "/delete", follow_redirects=False).status_code == 303
    assert owner.get(review_url).status_code == 404


def test_daily_limit(owner, pg_conn, org_id, test_user, scripted_llm, monkeypatch):
    monkeypatch.setattr(tools, "DAILY_LIMIT", 0)
    resp = _post(owner)
    assert resp.status_code == 422 and "limit" in resp.text


def test_settings_and_guidelines_are_saved_for_the_person(owner, pg_conn, org_id, test_user):
    from pmo_agents.coaching import settings as cs
    resp = owner.post(f"/orgs/{org_id}/coaching/settings", data={"role_level": "Program manager", "focus": ["risk"]}, follow_redirects=False)
    assert resp.status_code == 303
    assert owner.post(f"/orgs/{org_id}/coaching/settings", data={"focus": ["risk", "decisions", "clarity"]}, follow_redirects=False).headers["location"].count("error=") == 1
    owner.post(f"/orgs/{org_id}/coaching/guidelines", files={"file": ("expectations.txt", b"Leaders name owners.", "text/plain")})
    saved = cs.fetch_settings(pg_conn, org_id, str(test_user["id"]))
    assert saved["level"] == "Program manager" and saved["focus"] == ["risk"]
    assert saved["guidelines_name"] == "expectations.txt" and saved["guidelines"] == "Leaders name owners."
    page = owner.get(f"/orgs/{org_id}/coaching").text
    assert "Make coaching yours" in page and "expectations.txt" in page and "Your focus" in page
    owner.post(f"/orgs/{org_id}/coaching/guidelines/delete")
    assert cs.fetch_settings(pg_conn, org_id, str(test_user["id"]))["guidelines"] is None


@pytest.fixture(autouse=True)
def _purchased_addon(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "coaching")
