import pytest

from pmo_agents import llm_router, llm_usage, usage_meter
from pmo_agents.config import settings
from pmo_agents.worker.limits import set_limits


@pytest.fixture(autouse=True)
def live_ai(monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", True)
    monkeypatch.setattr(llm_router, "simulated", lambda: False)
    usage_meter._CACHE.clear()


def spend(conn, org_id, usd):
    """Website usage worth roughly `usd` dollars."""
    tokens = int(usd * 1_000_000 / settings.llm_input_usd_per_million_tokens)
    llm_usage.record_on_demand(conn, org_id, tokens, 0)


def test_states_follow_the_budget(pg_conn, org_id):
    assert usage_meter.snapshot(pg_conn, org_id, can_see_money=True)["state"] == "no_limit"
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    assert usage_meter.snapshot(pg_conn, org_id, can_see_money=True)["state"] == "normal"
    spend(pg_conn, org_id, 8.5)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=True)
    assert snap["state"] == "near" and snap["show_on_today"] and snap["percent"] == 85
    spend(pg_conn, org_id, 2)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=True)
    assert snap["state"] == "paused" and snap["percent"] == 100
    assert snap["website_usd"] == pytest.approx(10.5, abs=0.1) and snap["background_usd"] == 0


def test_numbers_match_the_budget_guard(pg_conn, org_id):
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    spend(pg_conn, org_id, 3)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=True)
    ledger = llm_usage.usage_by_org(pg_conn, days=30, org_id=org_id)[0]
    assert snap["spend_usd"] == pytest.approx(ledger["cost_usd"], abs=0.01)


def test_a_member_never_gets_dollar_figures(pg_conn, org_id):
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    spend(pg_conn, org_id, 9)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=False)
    assert snap["state"] == "near" and snap["show_on_today"]
    assert not {"spend_usd", "budget_usd", "percent", "calls_used_24h", "background_usd"} & set(snap)


def test_another_orgs_use_does_not_count(pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    spend(pg_conn, other, 50)
    assert usage_meter.snapshot(pg_conn, org_id, can_see_money=True)["state"] == "normal"


def test_ai_off_and_simulated_show_no_bar(pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(llm_router, "simulated", lambda: True)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=True)
    assert snap["state"] == "simulated" and not snap["show_on_today"] and snap["budget_usd"] is None
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    assert usage_meter.snapshot(pg_conn, org_id, can_see_money=True)["state"] == "off"


def test_wording_says_last_30_days_never_this_month(pg_conn, org_id):
    for state_text in usage_meter.MEMBER_TEXT.values():
        assert "this month" not in state_text.lower()


def test_reading_the_meter_makes_no_model_call(pg_conn, org_id, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("model call")
    monkeypatch.setattr(llm_usage, "check_on_demand_budget", boom)
    usage_meter.snapshot(pg_conn, org_id, can_see_money=True)


def notices(conn, org_id):
    return [r["kind"] for r in conn.execute(
        "SELECT kind FROM notifications WHERE org_id = %s AND kind LIKE 'ai_usage_%%' ORDER BY kind", (org_id,)).fetchall()]


def test_notices_fire_once_per_level_and_carry_no_dollars(pg_conn, org_id):
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    assert usage_meter.notify_thresholds(pg_conn) == 0
    spend(pg_conn, org_id, 8.5)
    assert usage_meter.notify_thresholds(pg_conn) == 1
    assert usage_meter.notify_thresholds(pg_conn) == 0          # a rerun or retry makes no second notice
    assert notices(pg_conn, org_id) == ["ai_usage_80"]
    spend(pg_conn, org_id, 2)
    assert usage_meter.notify_thresholds(pg_conn) == 1
    assert notices(pg_conn, org_id) == ["ai_usage_100", "ai_usage_80"]
    assert usage_meter.notify_thresholds(pg_conn) == 0
    text = " ".join(r["title"] + r["body"] for r in pg_conn.execute(
        "SELECT title, body FROM notifications WHERE org_id = %s AND kind LIKE 'ai_usage_%%'", (org_id,)).fetchall())
    assert "$" not in text


def test_a_dismissed_notice_is_not_recreated(pg_conn, org_id):
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    spend(pg_conn, org_id, 9)
    usage_meter.notify_thresholds(pg_conn)
    pg_conn.execute("UPDATE notifications SET status = 'dismissed' WHERE org_id = %s", (org_id,))
    assert usage_meter.notify_thresholds(pg_conn) == 0


def test_no_notice_without_a_budget_or_with_ai_off(pg_conn, org_id, monkeypatch):
    spend(pg_conn, org_id, 50)
    assert usage_meter.notify_thresholds(pg_conn) == 0
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    assert usage_meter.notify_thresholds(pg_conn) == 0
    assert notices(pg_conn, org_id) == []


def test_another_orgs_notice_is_not_blocked(pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    for o in (org_id, other):
        set_limits(pg_conn, o, monthly_budget_usd=10)
        spend(pg_conn, o, 9)
    assert usage_meter.notify_thresholds(pg_conn) == 2


def test_lite_accounts_say_ondatrace_funds_no_ai_and_get_no_notices(pg_conn, org_id):
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    set_limits(pg_conn, org_id, monthly_budget_usd=10)
    spend(pg_conn, org_id, 9)
    snap = usage_meter.snapshot(pg_conn, org_id, can_see_money=True)
    assert snap["state"] == "lite" and not snap["show_on_today"] and snap["budget_usd"] is None
    assert "Claude or ChatGPT" in snap["message"] and "unlimited" not in snap["message"].lower()
    assert usage_meter.notify_thresholds(pg_conn) == 0
