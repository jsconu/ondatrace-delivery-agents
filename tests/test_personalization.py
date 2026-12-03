import io

import docx
import pytest

from pmo_agents.coaching import settings as cs
from pmo_agents.coaching.agent import coach
from pmo_agents.industry_watch import tools as iw
from pmo_agents.industry_watch.brief import Brief
from tests.fixtures.personas import FakeLLMClient, tool_call_result


def _user(conn, email="me@example.com"):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])


def _project(conn, org_id, name):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id", (org_id, name),
    ).fetchone()["id"])


def _item(conn, org_id, project_id, url, kind="regulation", urgency="act"):
    return iw.save_item(conn, org_id, {
        "url": url, "title": "T", "source_name": None, "published": None, "kind": kind, "urgency": urgency,
        "summary": "S", "why_it_matters": "W", "suggested_action": "A",
        "influence": "X changes what this project has to include.",
        "people_side": [["Tell support.", "inference"]], "project_ids": [project_id],
    })


# --- coaching settings ---

def test_level_comes_from_the_sign_up_answer_until_the_person_changes_it(pg_conn, org_id):
    me = _user(pg_conn)
    assert cs.fetch_settings(pg_conn, org_id, me, "svp_vp")["level"] == "VP or head of delivery"
    assert cs.fetch_settings(pg_conn, org_id, me, None)["level_source"] == "default"
    cs.save_preferences(pg_conn, org_id, me, "Program manager", ["risk", "decisions", "clarity", "nonsense"])
    saved = cs.fetch_settings(pg_conn, org_id, me, "svp_vp")
    assert saved["level"] == "Program manager" and saved["level_source"] == "you"
    assert saved["focus"] == ["risk", "decisions"]


def test_guidelines_from_word_and_text_files():
    doc = docx.Document()
    doc.add_paragraph("Leaders close every decision with an owner and a date.")
    buf = io.BytesIO()
    doc.save(buf)
    assert "owner and a date" in cs.extract_text("framework.docx", buf.getvalue())
    assert cs.extract_text("notes.md", "Be direct.".encode()) == "Be direct."
    with pytest.raises(cs.GuidelinesError, match="Upload a PDF"):
        cs.extract_text("image.png", b"x")
    with pytest.raises(cs.GuidelinesError, match="couldn't read"):
        cs.extract_text("broken.pdf", b"not a pdf")


def test_settings_reach_the_coaching_prompt(pg_conn, org_id):
    me = _user(pg_conn)
    cs.save_preferences(pg_conn, org_id, me, "Director of delivery", ["decisions"])
    cs.save_guidelines(pg_conn, org_id, me, "Kestrel expectations.docx", "Leaders name owners and dates.")
    settings = cs.fetch_settings(pg_conn, org_id, me)
    llm = FakeLLMClient([tool_call_result([("1", "finish_review", {"summary": "s", "focus": "f"})])])

    coach("email", "Update", "Hi all, quick update.", llm, settings=settings)

    system = llm.system_log[0]
    assert "expected of a Director of delivery" in system
    assert "wants to work on Decisions and follow-through" in system
    assert "<company_expectations>\nLeaders name owners and dates.\n</company_expectations>" in system


# --- industry watch: tuning and embedding in Today ---

def test_prompts_go_inside_the_suggestion_about_the_same_project(pg_conn, org_id):
    portal, api = _project(pg_conn, org_id, "Portal"), _project(pg_conn, org_id, "API")
    _item(pg_conn, org_id, portal, "https://a.example/1")
    _item(pg_conn, org_id, api, "https://a.example/2")
    today = [{"kind": "contradiction", "project_ids": [portal]}]

    unmatched = iw.attach_prompts(Brief(pg_conn, org_id).needs_action(), today)

    assert [p["url"] for p in today[0]["industry_prompts"]] == ["https://a.example/1"]
    assert [p["url"] for p in unmatched] == ["https://a.example/2"]


def test_less_keeps_only_items_that_need_a_decision_and_more_goes_first(pg_conn, org_id):
    p = _project(pg_conn, org_id, "Portal")
    _item(pg_conn, org_id, p, "https://a.example/market-watch", kind="market", urgency="watch")
    _item(pg_conn, org_id, p, "https://a.example/market-act", kind="market", urgency="act")
    _item(pg_conn, org_id, p, "https://a.example/sec-watch", kind="security", urgency="watch")
    iw.save_weights(pg_conn, org_id, {"market": "less", "security": "more", "vendor": "bogus"})

    urls = [i["url"] for i in Brief(pg_conn, org_id).stories()]

    assert "https://a.example/market-watch" not in urls
    assert urls == ["https://a.example/market-act", "https://a.example/sec-watch"]
    assert iw.fetch_profile(pg_conn, org_id)["kind_weights"] == {"market": "less", "security": "more"}


def test_suggestions_come_from_the_orgs_own_projects_and_are_added_once(pg_conn, org_id):
    _project(pg_conn, org_id, "Customer Launch")
    profile = iw.fetch_profile(pg_conn, org_id)
    suggested = iw.suggestions(pg_conn, org_id, profile)
    assert {"field": "topics", "value": "Customer Launch", "why": "An active project"} in suggested

    iw.add_to_profile(pg_conn, org_id, "topics", "Customer Launch")
    iw.add_to_profile(pg_conn, org_id, "topics", "customer launch")
    profile = iw.fetch_profile(pg_conn, org_id)
    assert profile["topics"] == "Customer Launch"
    assert not any(s["value"] == "Customer Launch" for s in iw.suggestions(pg_conn, org_id, profile))
