"""Paired local comparison of the old lookup/batch and indexed identifier projection.

Same fixture, clock, connection and authorization. No model calls; all scratch data rolls back.
"""
import argparse
import hashlib
import json
import statistics
import sys
import time
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from benchmarks.daily_value.scale import seed
from scripts.longitudinal_memory_scale import _connect
from pmo_agents.portfolio_intelligence import longitudinal_memory as memory
from pmo_agents.config import settings


def measure(rows,repeat):
    with _connect() as conn:
        try:
            org,user=seed(conn,rows,3)
            conn.execute('ANALYZE decision_proposal_links')
            now=datetime.now(timezone.utc)
            samples={'before':[],'after':[]}
            hashes={}
            for n in range(repeat+1):
                for label in (['before','after'] if n%2==0 else ['after','before']):
                    settings.memory_indexed_link_lookup=label=='after'
                    memory.BATCH_SIZE=250
                    start=time.perf_counter()
                    report=memory.build_memory(conn,org,user,as_of=now)
                    elapsed=(time.perf_counter()-start)*1000
                    hashes[label]=hashlib.sha256(json.dumps(report,sort_keys=True,default=str).encode()).hexdigest()
                    if n:
                        samples[label].append(round(elapsed,3))
            if hashes['before']!=hashes['after']:
                raise RuntimeError('Authorized reports differ; do not report a speed advantage.')
            return {'approved_changes':rows,'identical_authorized_report':True,'samples_ms':samples,
                    'median_ms':{k:statistics.median(v) for k,v in samples.items()},
                    'max_ms':{k:max(v) for k,v in samples.items()}}
        finally:
            conn.rollback()
            settings.memory_indexed_link_lookup=True
            memory.BATCH_SIZE=250


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes',type=int,nargs='+',default=[1000,20000])
    parser.add_argument('--repeat',type=int,default=3)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.repeat<1 or any(n<100 for n in args.sizes):
        parser.error('At least one repeat and at least 100 rows required.')
    result={'kind':'paired-memory-reader','model_calls':0,'results':[measure(n,args.repeat) for n in args.sizes],
            'limits':['Synthetic local warmed reads; not production p95.','Same 250-row batches and current table statistics for both readers.',
                      'No source bodies or permission-derived summaries are cached.','Performance target requires representative production measurement.']}
    args.out.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))


if __name__=='__main__':
    main()
