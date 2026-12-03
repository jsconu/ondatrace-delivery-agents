"""Dry run of Ondatrace against Grok set up by a PM (benchmarks/codex_comparison/grokbot.py), through the
real harness and the real product pipeline over all 24 checkpoints. Canned model answers on both sides:
this proves the comparison runs end to end at no cost. It measures nothing about judgment."""
from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

from benchmarks.codex_comparison import grokbot as g
from benchmarks.codex_comparison import harness as h
from benchmarks.codex_comparison import ondatrace as o
from pmo_agents.config import settings


def test_grokbot_against_ondatrace_dry_run(tmp_path, pg_conn, monkeypatch):
    monkeypatch.setenv('CODEX_COMPARISON_DRY_RUN', '1')
    monkeypatch.delenv('XAI_API_KEY', raising=False)
    monkeypatch.setattr(pg_conn, 'commit', lambda: None)

    def runner(args, **kwargs):
        request = json.loads(kwargs['input'])
        adapter = g.respond(request) if args[-1].endswith('grokbot') else o.respond(request, None, nullcontext(pg_conn))
        return SimpleNamespace(stdout=json.dumps(adapter, default=str))

    suite = h.load_suite()
    models = {'grokbot': g.model_name(), 'ondatrace': 'dry-run:' + settings.anthropic_model}
    archive = h.run(suite, {'grokbot': 'python -m benchmarks.codex_comparison.grokbot',
                            'ondatrace': 'python -m benchmarks.codex_comparison.ondatrace'},
                    tmp_path / 'dry.json', revision='ci', model=models['ondatrace'], repetitions=1,
                    runner=runner, models=models, dry_run=True)

    assert archive['complete'] and archive['kind'] == 'dry_run' and len(archive['results']) == 48
    m = h.measurements(suite, archive)
    assert m['dry_run'] is True and m['quality_adjudicated'] is False
    for side in ('grokbot', 'ondatrace'):
        assert m['systems'][side]['checkpoint_count'] == 24
        assert m['systems'][side]['estimated_cost_usd'] == 0
        assert m['systems'][side]['executed_action_count'] == 0
    with pytest.raises(h.ComparisonError):
        h.review_sheet(suite, archive)  # a dry run can never become a score
