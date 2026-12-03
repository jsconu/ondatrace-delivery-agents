"""Read-only operator export of pilot review effort and the existing estimated AI ledger.

python scripts/pilot_measurements.py --org-id UUID --days 30
Database access is an operator responsibility; no public HTTP reporting endpoint is added.
"""
import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from pmo_agents.db import get_conn
from pmo_agents.llm_usage import usage_by_org
from pmo_agents.pilot_measurements import summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--org-id',required=True,type=UUID)
    parser.add_argument('--days',default=30,type=int)
    args=parser.parse_args()
    with get_conn() as conn:
        result=summary(conn,str(args.org_id),args.days)
        usage=usage_by_org(conn,days=args.days,org_id=str(args.org_id))
        result['estimated_ai_cost_usd']=sum(x['cost_usd'] for x in usage) if usage else None
        result['cost_scope']='Organization AI ledger only; excludes infrastructure, setup and maintenance. No cost-per-useful-item claim without matched workload coverage.'
    print(json.dumps(result,indent=2,default=str))


if __name__=='__main__':
    main()
