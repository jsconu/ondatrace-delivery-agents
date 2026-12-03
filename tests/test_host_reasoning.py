"""Cross-source findings filed by a member's own assistant (host_reasoning.py): same checks as the server's pass."""
import uuid

import pytest

from pmo_agents import host_reasoning as hr
from pmo_agents import portfolio_reasoning as pr
from tests.test_portfolio_reasoning import ORION, VEGA, _message, _open, _owner, portfolio  # noqa: F401


def _label(read, text):
    data = read["quoted_source_data"]
    return next(e["label"] for e in data["evidence_seen_before"] + data["evidence_new_since_last_pass"] if e["text"] == text)


def _finding(key, read, status="will_break", **threat):
    return {"key": key, "headline": key, "why": "Orion now lands after Vega needs it.", "action": "Coordinate.",
            "severity": "high", "projects": ["Vega"], "evidence": [_label(read, VEGA), _label(read, ORION)],
            "threatens": {"kind": "date", "what": key, "status": status, **threat}}


def test_a_members_assistant_reads_the_sources_and_files_a_checked_finding(pg_conn, org_id, portfolio):
    owner = _owner(pg_conn, org_id)
    read = hr.read(pg_conn, org_id, owner)
    assert read["source_count"] == 2 and read["rules"] == pr.SYSTEM and read["report_format"] == pr.TOOL["input_schema"]

    request = str(uuid.uuid4())
    report = {"insights": [_finding("vega at risk", read), _finding("only less margin", read, status="exposed"),
                           {**_finding("made up", read), "evidence": ["E99"]}]}
    result = hr.submit(pg_conn, org_id, owner, read["snapshot"], request, report)

    assert result["filed"] and result["open_findings"] == 1 and result["held_back"] == {"nothing_broken_yet": 1}
    assert [r["headline"] for r in _open(pg_conn, org_id)] == ["vega at risk"]
    # A retry of the same request files nothing twice and gets the same answer.
    again = hr.submit(pg_conn, org_id, owner, read["snapshot"], request, report)
    assert again["duplicate"] and again["open_findings"] == 1 and len(_open(pg_conn, org_id)) == 1
    # The next read shows the finding as already tracked, so the assistant keeps or resolves it by key.
    assert [t["key"] for t in hr.read(pg_conn, org_id, owner)["quoted_source_data"]["insights_you_are_tracking"]] == ["vega at risk"]


def test_a_report_against_changed_sources_is_refused(pg_conn, org_id, portfolio):
    vega, _ = portfolio
    owner = _owner(pg_conn, org_id)
    read = hr.read(pg_conn, org_id, owner)
    _message(pg_conn, org_id, "Orion API delivery moved again, to Oct 27.", vega)

    with pytest.raises(ValueError, match="changed since you read them"):
        hr.submit(pg_conn, org_id, owner, read["snapshot"], str(uuid.uuid4()), {"insights": [_finding("vega at risk", read)]})
    assert _open(pg_conn, org_id) == []


def test_portfolio_access_is_required(pg_conn, org_id, member_id, portfolio):
    pg_conn.execute("UPDATE user_orgs SET is_owner = false, can_access_portfolio = false WHERE user_id = %s", (member_id,))
    with pytest.raises(PermissionError):
        hr.read(pg_conn, org_id, member_id)
    with pytest.raises(PermissionError):
        hr.submit(pg_conn, org_id, member_id, "x", str(uuid.uuid4()), {"insights": []})


def test_lite_owner_can_read_their_sources_and_file_findings(pg_conn, org_id, portfolio):
    """The free plan runs on the person's own Claude (owner decision 2026-11-14): reading and filing are allowed."""
    from pmo_agents.billing.lite_store import create_lite_plan

    owner = _owner(pg_conn, org_id)
    # The shared test org is billing-exempt, which correctly prevents Lite activation.
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    read = hr.read(pg_conn, org_id, owner)
    assert read["source_count"] == 2
    result = hr.submit(pg_conn, org_id, owner, read["snapshot"], str(uuid.uuid4()),
                       {"insights": [_finding("vega at risk", read)]})
    assert result["filed"] and result["open_findings"] == 1


def test_a_team_members_own_saved_update_is_reviewed_in_their_own_pass_first(pg_conn, org_id, portfolio):
    from pmo_agents import host_evidence_store as store
    vega, orion = portfolio
    owner = _owner(pg_conn, org_id)
    assert hr.read(pg_conn, org_id, owner)["source_count"] == 2
    saved = store.submit(pg_conn, org_id, owner, vega, "claude", "gmail", "Vendor said Vega slips a week.",
                         request_id=str(uuid.uuid4()))
    assert saved["saved"]
    read = hr.read(pg_conn, org_id, owner)
    assert "Vendor said Vega slips a week." in str(read["quoted_source_data"])
    assert "your own saved updates" in read["reviewing"]
    own = next(e["label"] for e in read["quoted_source_data"]["evidence_new_since_last_pass"]
               if "slips a week" in e["text"])
    report = {"insights": [{**_finding("vega slips", read), "evidence": [own, _label(read, ORION)]}]}
    request_id = str(uuid.uuid4())
    result = hr.submit(pg_conn, org_id, owner, read["snapshot"], request_id, report)
    assert result["open_findings"] == 1
    # Once that pass has run, the next read is the whole team's again.
    assert hr.read(pg_conn, org_id, owner)["reviewing"] == "what everyone on the team can read"
    assert hr.submit(pg_conn, org_id, owner, read["snapshot"], request_id, report)["duplicate"]
    with pytest.raises(ValueError, match="different report"):
        hr.submit(pg_conn, org_id, owner, read["snapshot"], request_id, {"insights": []})


def test_host_finding_reaches_leader_only_as_consented_takeaway(pg_conn, org_id, portfolio, member_id):
    from pmo_agents import host_evidence_store as store, leader_sharing
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView

    pm = _owner(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET work_role='leader', can_access_portfolio=true WHERE org_id=%s AND user_id=%s",
                    (org_id, member_id))
    note = "Vendor asked to move the staging deadline by one week."
    saved = store.submit(pg_conn, org_id, pm, portfolio[0], "claude", "slack", note, request_id=str(uuid.uuid4()))
    read = hr.read(pg_conn, org_id, pm)
    report = {"insights": [{**_finding("Staging misses the launch window", read),
                            "evidence": [_label(read, note), _label(read, ORION)]}]}
    assert hr.submit(pg_conn, org_id, pm, read["snapshot"], str(uuid.uuid4()), report)["open_findings"] == 1
    mid = pg_conn.execute("SELECT id FROM inbox_messages WHERE org_id=%s AND external_id=%s",
                          (org_id, saved["evidence_id"])).fetchone()["id"]
    fid = str(pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s AND finding_type=%s",
                              (org_id, pr.FINDING_TYPE)).fetchone()["id"])
    def leader_view():
        return AttentionView(pg_conn, org_id, member_id).item("finding", fid)
    assert leader_view() is None
    leader_sharing.decide(pg_conn, org_id, pm, message_ids=[str(mid)], share=True)
    item = leader_view()
    assert item and item["takeaway_only"] and note not in str(item)
    assert note not in str(hr.read(pg_conn, org_id, member_id))
    leader_sharing.decide(pg_conn, org_id, pm, message_ids=[str(mid)], share=False)
    assert leader_view() is None
