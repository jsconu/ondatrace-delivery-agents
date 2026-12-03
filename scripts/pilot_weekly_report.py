"""The weekly report for one pilot organization (pmo_agents/pilot_report.py). Read-only; no AI calls.

    python scripts/pilot_weekly_report.py --org-id UUID [--days 7] [--json]

Prints a short plain-language page (or JSON with --json): time to first useful item, what was acted
on, what was reported wrong, decisions recorded, who used it, analyses run and AI cost, and the
questions to ask the sponsor that the app can't answer. No source text, headlines or names.
"""
import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

_REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (_REPO_ROOT, _REPO_ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from pmo_agents.db import get_conn
from pmo_agents.pilot_report import as_markdown, weekly


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--org-id", required=True, type=UUID)
    parser.add_argument("--days", default=7, type=int)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    with get_conn() as conn:
        report = weekly(conn, str(args.org_id), days=args.days)
    print(json.dumps(report, indent=2, default=str) if args.json else as_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
