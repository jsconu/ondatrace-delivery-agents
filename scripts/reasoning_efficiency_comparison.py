"""Local paired unchanged scans and correction-aware generic replay. No model APIs.

Costs are actual SQL/client-allocation measurements, not projected invoices.
Quality scores are development rule simulations, not model accuracy evidence.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts import longitudinal_memory_scale as local
from benchmarks.daily_value.scale import seed, MeasuredConnection
from pmo_agents import portfolio_reasoning as pr, reasoning_revisions
from pmo_agents.llm_client import LLMTurnResult, ToolCall


class NoFindings:
    def __init__(self): self.calls = 0
    def send(self, **kwargs):
        self.calls += 1
        return LLMTurnResult('', [ToolCall('r', 'report_insights', {'insights': []})], 'tool_use', [])


def unchanged(sizes, repeat):
    output = []
    original = reasoning_revisions.reusable
    for count in sizes:
        conn = local._connect()
        conn.prepare_threshold = None
        try:
            started = time.perf_counter()
            org, viewer = seed(conn, count, 3)
            seed_ms = (time.perf_counter() - started) * 1000
            clock = datetime.now(timezone.utc)
            meter = MeasuredConnection(conn)
            fake = NoFindings()
            pr.run_pass(meter, org, llm_client=fake, now=clock)
            samples = {'full_fingerprint_control': [], 'revision_check': []}
            for iteration in range(repeat + 1):
                order = list(samples)
                if iteration % 2: order.reverse()
                for label in order:
                    reasoning_revisions.reusable = original if label == 'revision_check' else lambda *a: False
                    meter.reset()
                    calls = fake.calls
                    tracemalloc.start()
                    started = time.perf_counter()
                    outcome = pr.run_pass(meter, org, llm_client=fake, now=clock + timedelta(minutes=1))
                    wall_ms = (time.perf_counter() - started) * 1000
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                    assert outcome == {'skipped': 'unchanged'} and fake.calls == calls
                    if iteration:
                        samples[label].append(dict(sql_calls=meter.calls, rows_fetched=meter.rows,
                            wall_ms=round(wall_ms,3), python_peak_bytes=peak, simulated_inference_calls=0))
            medians = {label: {key: statistics.median(s[key] for s in values)
                              for key in ('sql_calls','rows_fetched','wall_ms','python_peak_bytes')}
                       for label,values in samples.items()}
            output.append(dict(records=count, years=3, seed_ms=round(seed_ms,3), samples=samples,
                               medians=medians, outputs_identical=True))
            print(f'{count} history rows: {medians}', flush=True)
        finally:
            reasoning_revisions.reusable = original
            if tracemalloc.is_tracing(): tracemalloc.stop()
            conn.rollback(); conn.close()
    return output


def replay(days):
    from benchmarks.longterm.generate import generate
    from benchmarks.longterm.simulated_head_to_head import packet_for, score_checkpoint, aggregate
    from benchmarks.longterm.generic_correction_control import CorrectionAwareGeneric, distinct
    from benchmarks.comparison.adapters import ondatrace as od
    from pmo_agents import llm_router
    from pmo_agents.config import settings
    from pmo_agents.llm_simulated import SimulatedClient
    original = llm_router.client_for
    saved = settings.ai_main_model, settings.ai_light_model, settings.ai_portfolio_fast_model
    def offline(model, *a, **kw):
        if not model.startswith('simulated:'):
            raise RuntimeError('Non-simulated provider calls are blocked in this comparison.')
        return original(model,*a,**kw)
    llm_router.client_for = offline
    settings.ai_main_model = settings.ai_light_model = 'simulated:rules'
    settings.ai_portfolio_fast_model = ''
    def connect():
        c = local._connect(); c.prepare_threshold = None; return c
    od.CONNECT, od.LLM_CLIENT = connect, SimulatedClient()
    rows, generic = [], CorrectionAwareGeneric()
    suite = generate(days=days, every=3, per_day=20, seed=7)
    checkpoints = [c for c in suite['cases'][0]['checkpoints'] if c['minute']//1440 < 120 or
                   c['minute']//1440 in (150,180,270,366,540,729)]
    try:
        with tempfile.TemporaryDirectory(prefix='efficiency-replay-') as td:
            for cp in checkpoints:
                packet = packet_for(cp, str(Path(td)/'state.json'))
                responses = {'ondatrace': od.respond(packet), 'generic_correction_aware': generic.respond(packet)}
                rows.append(dict(checkpoint=cp['id'], day=cp['minute']//1440, expected=cp['expected'], responses=responses,
                                 scores={k:score_checkpoint(cp['expected'],r['findings'],packet) for k,r in responses.items()}))
                print(cp['id'], {k:(r['caught'],r['expected'],r['false_alarms']) for k,r in rows[-1]['scores'].items()},flush=True)
            od.cleanup()
    finally:
        settings.ai_main_model, settings.ai_light_model, settings.ai_portfolio_fast_model = saved
        llm_router.client_for = original
    windows = {}
    for label,subset in [('short_30d',[r for r in rows if r['day'] < 30]), ('120d',[r for r in rows if r['day'] < 120]), ('sampled_long_tail',rows)]:
        windows[label] = dict(checkpoints=len(subset), systems={k:{**aggregate([r['scores'][k] for r in subset]), **distinct(subset,k)} for k in responses})
    return dict(generator=suite['generator'], windows=windows, checkpoints=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', type=int, nargs='+', default=[1000,5000])
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--days', type=int, choices=[120,730], default=730)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--skip-replay', action='store_true')
    args = parser.parse_args()
    if min(args.sizes) < 100 or args.repeat < 1: parser.error('Sizes >=100 and repeat >=1 required.')
    local._local_database_url()
    sources = ['src/pmo_agents/'+n for n in ('portfolio_reasoning.py','reasoning_revisions.py','reasoning_retrieval.py','reasoning_policy.py','source_facts.py','llm_client.py','reasoning_payload.py','source_access.py','portfolio_intelligence/evidence_chain.py','portfolio_intelligence/calibration.py','result_feedback.py','evidence_extraction/agent.py')]
    sources += ['db/migrations/121_reasoning_revisions.sql','db/migrations/122_feedback_origin.sql','benchmarks/longterm/generic_correction_control.py']
    result = dict(kind='offline-reasoning-efficiency-development-comparison', base_commit='17c4a79aaef6d5e0650dcfdd970b19a70ab5f645',
                  model_api_calls=0, model_api_spend_usd=0, source_sha256={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sources},
                  unchanged_scans=unchanged(args.sizes,args.repeat), limitations=[
        'Warmed local PGlite-compatible SQL execution, synthetic reviewed history. Native PostgreSQL concurrency/latency must be checked separately.',
        'Python traced allocations exclude database-server memory and total process RSS; seed time is descriptive and has no paired write-overhead control.',
        'Quality replay shares rule detectors and development fixtures. The generic control was improved after inspecting prior failures; it reads uncapped history. This is not held-out model-quality evidence.',
        'After day 110 the fixture adds noise and tests persistence. It does not supply two years of newly arising risks.',
        'No end-to-end real-provider invoice comparison. Fast routing remains disabled during this rule replay; routing is verified separately with scripted regression tests.',
        'Source-fact extraction is exercised in regression tests, not guaranteed complete by simulated extraction. Source-fact tools may add extraction turns; stage metering must measure that tradeoff.' ])
    if not args.skip_replay: result['replay'] = replay(args.days)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,indent=2,default=str)+'\n')
    print('Saved',args.out,flush=True)

if __name__ == '__main__': main()
