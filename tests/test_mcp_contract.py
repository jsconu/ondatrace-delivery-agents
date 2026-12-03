"""MCP-10: the assistant tool contract is recorded, classified and changelogged (src/pmo_agents/mcp_contract.py)."""
from __future__ import annotations

import copy

from pmo_agents import mcp_contract as mc


def test_live_tools_match_the_committed_snapshot():
    live = mc.live_snapshot()
    committed = mc.load_committed()
    assert committed is not None, "Run `python -m scripts.mcp_contract --update` to record the tool contract."
    diff = mc.compare(committed, live)
    assert mc.canonical(committed) == mc.canonical(live), (
        "The assistant tools changed. Run `python -m scripts.mcp_contract --update`, then add an entry to "
        "docs/implementation/mcp-changelog.md (connected assistants must refresh their tool list):\n  "
        + "\n  ".join(diff.lines() or ["(formatting only)"])
    )


def test_changelog_has_an_entry_for_the_current_contract():
    version = mc.contract_version(mc.live_snapshot())
    assert mc.changelog_mentions(version), f"Add a `{version}` entry to docs/implementation/mcp-changelog.md."


def test_snapshot_ignores_generated_titles_but_keeps_a_property_named_title():
    schema = {"title": "_xArguments", "type": "object",
              "properties": {"title": {"title": "Title", "type": "string"}}}
    assert mc._strip_titles(schema) == {"type": "object", "properties": {"title": {"type": "string"}}}


def _base() -> dict:
    return {"tools": {"propose_change": {
        "description": "Suggest a change.",
        "annotations": {"readOnlyHint": False},
        "input_schema": {"type": "object", "required": ["project"], "properties": {
            "project": {"type": "string", "description": "Name or ID"},
            "field": {"type": "string", "enum": ["target_date", "status"]},
            "evidence": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
        }},
        "output_schema": {"type": "object"},
        "ui_resource": None,
    }}}


def _changed(mutate) -> mc.ContractDiff:
    new = copy.deepcopy(_base())
    mutate(new["tools"]["propose_change"])
    return mc.compare(_base(), new)


def test_identical_contracts_have_no_difference():
    diff = mc.compare(_base(), copy.deepcopy(_base()))
    assert not diff.changed and diff.level == "none"


def test_removals_and_new_requirements_are_breaking():
    assert _changed(lambda t: t["input_schema"]["properties"].pop("field")).breaking == [
        "propose_change: argument `field` removed"]
    assert _changed(lambda t: t["input_schema"]["required"].append("field")).breaking == [
        "propose_change: argument `field` is now required"]

    def new_required(t):
        t["input_schema"]["properties"]["reason"] = {"type": "string"}
        t["input_schema"]["required"].append("reason")
    assert _changed(new_required).breaking == ["propose_change: new required argument `reason`"]
    assert mc.compare(_base(), {"tools": {}}).breaking == ["tool `propose_change` removed"]


def test_narrowing_types_values_hints_or_returns_is_breaking():
    assert "no longer accepts null" in _changed(
        lambda t: t["input_schema"]["properties"].__setitem__("evidence", {"type": "array", "items": {"type": "string"}})
    ).breaking[0]
    assert "dropped allowed values" in _changed(
        lambda t: t["input_schema"]["properties"]["field"].__setitem__("enum", ["target_date"])).breaking[0]
    assert "hints changed" in _changed(lambda t: t["annotations"].__setitem__("readOnlyHint", True)).breaking[0]
    assert _changed(lambda t: t.__setitem__("output_schema", {"type": "array"})).breaking == [
        "propose_change: return schema changed"]


def test_nested_or_constraint_changes_need_review_as_breaking():
    diff = _changed(lambda t: t["input_schema"]["properties"]["evidence"]["anyOf"][0]["items"].__setitem__("type", "object"))
    assert diff.level == "breaking" and "nested shape" in diff.breaking[0]
    diff = _changed(lambda t: t["input_schema"]["properties"]["project"].__setitem__("maxLength", 80))
    assert diff.level == "breaking"


def test_widening_is_additive():
    def optional_arg(t):
        t["input_schema"]["properties"]["task"] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert _changed(optional_arg).additive == ["propose_change: new optional argument `task`"]
    diff = _changed(lambda t: t["input_schema"]["properties"]["field"].__setitem__("enum", ["target_date", "status", "owner"]))
    assert diff.level == "additive" and "gained allowed values" in diff.additive[0]
    assert _changed(lambda t: t["input_schema"]["required"].remove("project")).additive == [
        "propose_change: argument `project` is now optional"]
    new_tool = copy.deepcopy(_base())
    new_tool["tools"]["rate_item"] = copy.deepcopy(new_tool["tools"]["propose_change"])
    assert mc.compare(_base(), new_tool).additive == ["new tool `rate_item`"]


def test_description_only_changes_are_wording():
    diff = _changed(lambda t: t.__setitem__("description", "Suggest one change."))
    assert diff.level == "wording" and diff.wording == ["propose_change: description changed"]
    diff = _changed(lambda t: t["input_schema"]["properties"]["project"].__setitem__("description", "Project name"))
    assert diff.level == "wording" and diff.wording == ["propose_change: argument `project` description changed"]


def test_version_changes_with_any_visible_change():
    base = _base()
    worded = copy.deepcopy(base)
    worded["tools"]["propose_change"]["description"] = "Different."
    assert mc.contract_version(base) == mc.contract_version(copy.deepcopy(base))
    assert mc.contract_version(base) != mc.contract_version(worded)
    assert len(mc.contract_version(base)) == 12


def test_every_tool_has_an_example_whose_request_fits_its_current_schema():
    import json

    from jsonschema import Draft202012Validator

    examples = json.loads((mc.SNAPSHOT_PATH.parent / "examples.json").read_text(encoding="utf-8"))["examples"]
    tools = mc.live_snapshot()["tools"]
    assert set(examples) == set(tools), "Re-run `python -m scripts.mcp_examples` after adding or removing a tool."
    for name, example in examples.items():
        errors = sorted(e.message for e in Draft202012Validator(tools[name]["input_schema"]).iter_errors(example["request"]))
        assert not errors, f"{name} example request no longer fits its schema: {errors}. Re-run scripts.mcp_examples."



def test_widening_a_union_does_not_hide_a_changed_nested_item_contract():
    def mutate(tool):
        union=tool["input_schema"]["properties"]["evidence"]["anyOf"]
        union.append({"type":"object"})
        union[0]["items"]={"type":"object"}
    diff=_changed(mutate)
    assert diff.additive and diff.breaking and diff.level == "breaking"


def test_top_level_input_constraints_are_not_silently_ignored():
    diff=_changed(lambda t:t["input_schema"].__setitem__("additionalProperties",False))
    assert diff.level == "breaking" and "top-level" in diff.breaking[0]


def test_removing_an_enum_limit_is_reported_as_additive():
    diff=_changed(lambda t:t["input_schema"]["properties"]["field"].pop("enum"))
    assert diff.level == "additive" and "no longer limited" in diff.additive[0]


def test_all_recorded_responses_fit_the_decoded_contract():
    import json
    from jsonschema import Draft202012Validator
    examples = json.loads((mc.SNAPSHOT_PATH.parent / "examples.json").read_text())["examples"]
    for name, tool in mc.live_snapshot()["tools"].items():
        schema = tool["decoded_output_schema"]
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(examples[name]["response"])


def test_decoded_response_changes_are_detected_even_with_the_same_transport():
    before = mc.live_snapshot()
    after = copy.deepcopy(before)
    after["tools"]["list_projects"]["decoded_output_schema"]["anyOf"][0]["properties"]["projects"]["items"]["properties"]["project_id"] = {"type": "integer"}
    assert mc.compare(before, after).level == "breaking"


def test_project_response_contract_rejects_a_missing_project_identity():
    import json
    import pytest
    from jsonschema import Draft202012Validator, ValidationError
    example = json.loads((mc.SNAPSHOT_PATH.parent / "examples.json").read_text())["examples"]["list_projects"]["response"]
    del example["projects"][0]["project_id"]
    with pytest.raises(ValidationError):
        Draft202012Validator(mc.live_snapshot()["tools"]["list_projects"]["decoded_output_schema"]).validate(example)


def test_multiple_union_enums_cannot_hide_narrowing_when_adding_null():
    before = _base()
    before["tools"]["propose_change"]["input_schema"]["properties"]["evidence"] = {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "integer", "enum": [1, 2]}]}
    after = copy.deepcopy(before)
    union = after["tools"]["propose_change"]["input_schema"]["properties"]["evidence"]["anyOf"]
    union[1]["enum"] = [1]
    union.append({"type": "null"})
    assert mc.compare(before, after).level == "breaking"


def test_changing_union_exclusivity_is_reviewed_even_when_types_widen():
    def mutate(tool):
        schema = tool["input_schema"]["properties"]["evidence"]
        schema["oneOf"] = schema.pop("anyOf") + [{"type": "object"}]
    assert _changed(mutate).level == "breaking"


def test_example_recorder_closes_connection_even_if_rollback_fails(monkeypatch):
    import pytest
    from scripts import mcp_examples
    closed = []
    class BrokenConnection:
        def rollback(self):
            raise RuntimeError("rollback failed")
        def close(self):
            closed.append(True)
    monkeypatch.setattr(mcp_examples.psycopg, "connect", lambda *args, **kwargs: BrokenConnection())
    def fail_seed(conn):
        raise RuntimeError("seed failed")
    monkeypatch.setattr(mcp_examples, "seed", fail_seed)
    with pytest.raises(RuntimeError, match="rollback failed"):
        mcp_examples.record("unused")
    assert closed == [True]


def test_live_fictional_scenario_validates_every_tool_response_without_models(monkeypatch):
    """Catch implementation drift even when nobody edits the declared payload schemas/examples."""
    from pmo_agents.config import settings
    from scripts import mcp_examples

    monkeypatch.setattr(settings, 'server_ai_enabled', False)
    # record validates each full response before shortening and rolls back all seeded records.
    recorded = mcp_examples.record(settings.test_database_url)['examples']
    assert set(recorded) == set(mc.live_snapshot()['tools'])
    errors = {name for name, example in recorded.items()
              if isinstance(example['response'], dict) and 'error' in example['response']}
    # This scenario deliberately prepares but never publishes a portfolio review.
    assert errors == {'create_project', 'get_latest_portfolio_review', 'prepare_followup_message', 'send_followup_message', 'schedule_followup_meeting', 'record_jira_date_reply'}
