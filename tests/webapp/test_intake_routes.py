from pmo_agents.entitlements import grant_entitlement
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from webapp.deps import get_llm_client
from webapp.main import app


def _script(results):
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient(results)


def test_start_new_intake_and_continue_conversation(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Thanks! What would you like to name this project?")])

    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "We need a new reporting tool."})
    assert resp.status_code == 200  # TestClient follows the redirect by default
    assert "We need a new reporting tool." in resp.text
    assert "Thanks! What would you like to name this project?" in resp.text

    project_id = str(resp.url).rstrip("/").rsplit("/", 1)[-1]

    _script([text_result("Got it, who is the sponsor?")])
    resp2 = client.post(f"/orgs/{org_id}/intake/{project_id}", data={"message": "Call it Reports Hub."})
    assert resp2.status_code == 200
    assert "Call it Reports Hub." in resp2.text
    assert "Got it, who is the sponsor?" in resp2.text


def test_finalizing_shows_finalized_state(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Sounds good, let's get started.")])
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "Kick off a new project."})
    project_id = str(resp.url).rstrip("/").rsplit("/", 1)[-1]

    _script([
        tool_call_result([
            ("c1", "save_charter_draft", {"fields": {
                "project_name": {"value": "Reports Hub", "confidence": "confirmed"},
                "sponsor": {"value": "Jane Doe", "confidence": "confirmed"},
                "problem_statement": {"value": "Manual reporting is slow", "confidence": "confirmed"},
                "target_completion_date": {"value": "Q3 2026", "confidence": "confirmed"},
                "objectives": {"items": [{"text": "Automate reporting", "confidence": "confirmed"}]},
                "success_criteria": {"items": [{"text": "Reports auto-generate", "confidence": "confirmed"}]},
                "scope_in": {"items": [{"text": "Reporting dashboard", "confidence": "confirmed"}]},
            }}),
            ("c2", "finalize_charter", {}),
        ]),
        text_result("All set, charter finalized!"),
    ])
    resp2 = client.post(f"/orgs/{org_id}/intake/{project_id}", data={"message": "That is everything, finalize it."})
    assert resp2.status_code == 200
    assert "Charter confirmed" in resp2.text
    assert f"/orgs/{org_id}/projects/{project_id}" in resp2.text
    # The charter summary screen (webapp/routes/intake.py's charter_state_from_extracted +
    # to_markdown) renders the actually-captured fields, not just a generic success message.
    assert "Reports Hub" in resp2.text
    assert "Jane Doe" in resp2.text
    assert "Q3 2026" in resp2.text

    # target_completion_date must actually persist to projects, not just live in the charter
    # summary rendered from intake_sessions.extracted_state.
    row = pg_conn.execute(
        "SELECT target_completion_date FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert row["target_completion_date"] == "Q3 2026"


def test_intake_new_form_prefills_textarea_from_query_param(client, org_id):
    resp = client.get(f"/orgs/{org_id}/intake/new?prefill=Redesign+the+onboarding+flow")
    assert resp.status_code == 200
    assert "Redesign the onboarding flow" in resp.text


def test_intake_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/intake/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_intake_without_entitlement_shows_graceful_error_not_500(client, org_id):
    # deliberately no grant_entitlement call -- org has no "intake" entitlement
    _script([text_result("unused")])
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "Start something."})
    assert resp.status_code == 200  # redirected back to the form with an error, not a 500
    assert "flash-error" in resp.text


def test_conversation_renders_model_offered_quick_reply_chips(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Thanks!")])
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "New project."})
    project_id = str(resp.url).rstrip("/").rsplit("/", 1)[-1]

    _script([
        tool_call_result([("c1", "offer_quick_replies", {"options": ["Yes", "No"]})]),
        text_result("Is this customer-facing?"),
    ])
    resp2 = client.post(f"/orgs/{org_id}/intake/{project_id}", data={"message": "Tell me more."})
    assert resp2.status_code == 200
    assert '<button type="submit" class="chip">Yes</button>' in resp2.text
    assert '<button type="submit" class="chip">No</button>' in resp2.text
    # the always-present fallback chip renders regardless of what the model offered
    assert "Not sure — skip for now" in resp2.text


def test_conversation_always_shows_fallback_skip_chip_even_with_no_model_offer(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("What's the project name?")])
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "New project."})
    assert "Not sure — skip for now" in resp.text


def test_conversation_shows_progress_estimate_and_hides_it_once_finalized(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("What's the project name?")])
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": "New project."})
    project_id = str(resp.url).rstrip("/").rsplit("/", 1)[-1]
    assert "complete" in resp.text
    assert "(estimate)" in resp.text

    _script([
        tool_call_result([
            ("c1", "save_charter_draft", {"fields": {
                "project_name": {"value": "Reports Hub", "confidence": "confirmed"},
                "sponsor": {"value": "Jane Doe", "confidence": "confirmed"},
                "problem_statement": {"value": "Manual reporting is slow", "confidence": "confirmed"},
                "objectives": {"items": [{"text": "Automate reporting", "confidence": "confirmed"}]},
                "success_criteria": {"items": [{"text": "Reports auto-generate", "confidence": "confirmed"}]},
                "scope_in": {"items": [{"text": "Reporting dashboard", "confidence": "confirmed"}]},
            }}),
            ("c2", "finalize_charter", {}),
        ]),
        text_result("All set!"),
    ])
    resp2 = client.post(f"/orgs/{org_id}/intake/{project_id}", data={"message": "That's everything."})
    assert "Charter confirmed" in resp2.text
    assert "(estimate)" not in resp2.text
