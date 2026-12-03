from webapp.mascot_quotes import (
    TASK_UPDATES_CAUGHT_UP_QUOTES,
    TASK_UPDATES_EMPTY_QUOTES,
    TASK_UPDATES_PENDING_QUOTES,
    task_updates_quote,
)


def test_task_updates_quote_pending_wins_over_history():
    quote = task_updates_quote(2, has_history=True)
    assert any(quote == t.format(n=2, s="s") for t in TASK_UPDATES_PENDING_QUOTES)


def test_task_updates_quote_pending_singular_has_no_trailing_s():
    quote = task_updates_quote(1, has_history=False)
    assert any(quote == t.format(n=1, s="") for t in TASK_UPDATES_PENDING_QUOTES)


def test_task_updates_quote_caught_up_when_no_pending_but_has_history():
    quote = task_updates_quote(0, has_history=True)
    assert quote in TASK_UPDATES_CAUGHT_UP_QUOTES


def test_task_updates_quote_empty_when_no_pending_and_no_history():
    quote = task_updates_quote(0, has_history=False)
    assert quote in TASK_UPDATES_EMPTY_QUOTES
