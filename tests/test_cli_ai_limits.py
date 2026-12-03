"""`python -m webapp.cli set-ai-limits` (pmo_agents/worker/limits.py)."""

import json

import pytest

from pmo_agents.worker.limits import llm_call_limit, monthly_budget_usd
from webapp import cli


@pytest.fixture()
def cli_conn(pg_conn, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def _same():
        yield pg_conn

    monkeypatch.setattr(cli, "get_conn", _same)
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    return pg_conn


def _run(monkeypatch, capsys, *argv):
    monkeypatch.setattr("sys.argv", ["cli", "set-ai-limits", *argv])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_sets_an_orgs_cap_and_budget(cli_conn, org_id, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, "--org-id", org_id, "--daily-calls", "80", "--monthly-budget", "250")

    assert out["limits"] == {"llm_calls_per_24h": 80, "monthly_budget_usd": 250.0}
    assert (llm_call_limit(cli_conn, org_id), monthly_budget_usd(cli_conn, org_id)) == (80, 250.0)


def test_without_an_org_sets_the_default(cli_conn, org_id, monkeypatch, capsys):
    assert _run(monkeypatch, capsys, "--monthly-budget", "100")["org_id"] == "default"
    assert monthly_budget_usd(cli_conn, org_id) == 100.0


def test_refuses_nothing_to_set_and_bad_values(cli_conn, org_id, monkeypatch, capsys):
    with pytest.raises(SystemExit, match="give --daily-calls"):
        _run(monkeypatch, capsys, "--org-id", org_id)
    with pytest.raises(SystemExit, match="more than"):
        _run(monkeypatch, capsys, "--org-id", org_id, "--monthly-budget", "0")


def test_provisioning_a_pilot_sets_its_budget_and_says_billing_is_separate(cli_conn, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["cli", "provision-pilot", "--name", "Acme Pilot", "--email",
                                     "lead@acme.example", "--monthly-budget", "150"])
    cli.main()
    out = json.loads(capsys.readouterr().out)
    assert out["monthly_ai_budget_usd"] == 150 and "pilot promotion code" in out["in_app_billing"]
    assert monthly_budget_usd(cli_conn, out["org_id"]) == 150.0
    org = cli_conn.execute("SELECT is_pilot, billing_exempt FROM orgs WHERE id = %s", (out["org_id"],)).fetchone()
    assert org["is_pilot"] is True and org["billing_exempt"] is False
    assert out["entitled_agents"] == []  # agents come from checkout


def test_a_free_pilot_skips_billing_and_gets_every_agent(cli_conn, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["cli", "provision-pilot", "--name", "Free Pilot", "--email",
                                     "lead@free.example", "--free"])
    cli.main()
    out = json.loads(capsys.readouterr().out)
    org = cli_conn.execute("SELECT billing_exempt FROM orgs WHERE id = %s", (out["org_id"],)).fetchone()
    assert org["billing_exempt"] is True and len(out["entitled_agents"]) == 10
