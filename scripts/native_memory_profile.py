"""Measure the existing memory reader on disposable, native local PostgreSQL.

No model calls or production data. Each scale measurement rolls its scratch history back.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from benchmarks.daily_value.scale import matrix
from scripts.longitudinal_memory_scale import _connect


def run(sizes, repeat):
    # _connect enforces APP_ENV=local and a loopback database host before connecting.
    with _connect() as conn:
        version = conn.execute('SELECT version() AS version').fetchone()['version']
        if 'emscripten' in version.lower() or 'pglite' in version.lower():
            raise ValueError('This diagnostic requires native PostgreSQL, not PGlite.')
    report = matrix(sizes=sizes, years=3, repeat=repeat)
    report.update(
        database_version=version,
        commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        source_sha256={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in (
            'src/pmo_agents/portfolio_intelligence/longitudinal_memory.py',
            'src/pmo_agents/portfolio_intelligence/evidence_chain.py',
            'scripts/longitudinal_memory_scale.py',
            'benchmarks/daily_value/scale.py',
            'scripts/native_memory_profile.py',
        )},
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', type=int, nargs='+', default=[1000, 5000, 20000])
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if not args.sizes or any(n < 100 for n in args.sizes) or args.repeat < 1:
        parser.error('Sizes must be at least 100 and repeat at least one.')
    report = run(args.sizes, args.repeat)
    rendered = json.dumps(report, indent=2) + '\n'
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered)
    print(rendered, end='')


if __name__ == '__main__':
    main()
