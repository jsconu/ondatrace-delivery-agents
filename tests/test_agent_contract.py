from pmo_agents.agent_contract import UNIVERSAL_AGENT_CONTRACT, apply_agent_contract


def test_apply_agent_contract_prepends_contract():
    prompt = apply_agent_contract("You are the Risk Agent.")
    assert prompt.startswith(UNIVERSAL_AGENT_CONTRACT)
    assert prompt.endswith("You are the Risk Agent.")


def test_apply_agent_contract_is_idempotent():
    once = apply_agent_contract("You are the Status Agent.")
    twice = apply_agent_contract(once)
    assert twice == once
    assert twice.count("Ondatrace agent operating contract:") == 1
