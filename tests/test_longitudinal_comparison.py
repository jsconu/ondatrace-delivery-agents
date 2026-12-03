"""Development suite protocol checks, not independent model-quality measurements."""
import copy
import json
from pathlib import Path

import pytest

from scripts import comparison_harness as h
from tests.test_comparison_adapters import ondatrace, _module, Scripted, _report

SUITE=Path(__file__).resolve().parents[1]/'benchmarks/comparison/longitudinal-v1.json'


def test_longitudinal_export_hides_answers_categories_and_private_text():
    suite,_=h.load_suite(SUITE)
    packets=list(h.packets(suite))
    assert len(packets)==24 and max(p['minute'] for p in packets)==730*1440
    for p in packets:
        assert 'expected' not in p and 'category' not in p
        if p['checkpoint_id'].endswith(('revoked','still_revoked')):
            assert 'PRIVATE-LEARNING-91' not in json.dumps(p)


def test_both_adapters_replay_all_checkpoints_with_disk_state_and_no_model_api(tmp_path,ondatrace,monkeypatch):
    suite,_=h.load_suite(SUITE)
    counts={'ondatrace':0,'assistant':0}
    for packet in h.packets(suite):
        # Load a fresh generic adapter instance each checkpoint: only its disk state persists.
        generic=_module('assistant')
        generic.LLM_CLIENT=Scripted(lambda *args:_report(tokens=(0,0)))
        for name,adapter in [('ondatrace',ondatrace),('assistant',generic)]:
            p={**packet,'state_path':str(tmp_path/f"{name}-{packet['case_id']}.json")}
            result=adapter.respond(p)
            h.validate_response(result)
            assert result['actions']==[] and Path(p['state_path']).exists()
            counts[name]+=1
    assert counts=={'ondatrace':24,'assistant':24}
    # Scripted answers exercise orchestration/permissions only. Do not score them as intelligence.


def test_nonchronological_clocks_rejected(tmp_path):
    suite,_=h.load_suite(SUITE)
    suite['cases'][0]['checkpoints'][1]['minute']=-1
    path=tmp_path/'bad.json';path.write_text(json.dumps(suite))
    with pytest.raises(ValueError,match='chronological'):h.load_suite(path)


def test_scoring_reports_category_recall_and_unknown_effort():
    from tests.test_comparison_harness import perfect_run,freeze
    suite,digest,run,judgments=perfect_run()
    for case in suite['cases']:
        for step in case['checkpoints']:
            for expected in step['expected']:expected['category']='memory'
    report=h.score(suite,digest,run,judgments)
    assert report['by_category']['memory']['recall']==1
    assert report['cost_per_catch_usd']>0 and report['review_minutes_per_catch']>0
    run['results'][0].pop('review_minutes');freeze(run,judgments)
    assert h.score(suite,digest,run,judgments)['review_minutes_per_catch'] is None
