import re

from pmo_agents.secret_game.trigger import TRIGGER_WORDS


def test_every_page_renders_a_real_trigger_word_on_the_html_tag(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    match = re.search(r'data-secret-word="([a-z]+)"', resp.text)
    assert match is not None
    assert match.group(1) in TRIGGER_WORDS


def test_pool_keeps_only_the_classic_hidden_adventure_words():
    """The active product no longer exposes gamification feature names. The hidden text adventure
    remains discoverable only through classic adventure easter-egg words."""
    assert set(TRIGGER_WORDS) == {"xyzzy", "plugh", "plover", "zork"}


def test_the_trigger_word_is_not_always_the_same(client, org_id):
    """Not a strict guarantee (random.choice can repeat), but with >=4 words and enough draws the
    odds of seeing only one value across 30 renders are astronomically small -- a real, if
    probabilistic, check that this isn't secretly hardcoded to one fixed word."""
    seen = set()
    for _ in range(30):
        resp = client.get(f"/orgs/{org_id}/today")
        match = re.search(r'data-secret-word="([a-z]+)"', resp.text)
        seen.add(match.group(1))
    assert len(seen) > 1
