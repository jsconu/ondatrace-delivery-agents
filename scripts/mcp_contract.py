"""Check or record the assistant tool contract (MCP-10). See src/pmo_agents/mcp_contract.py.

    python -m scripts.mcp_contract            # show what changed against the committed snapshot; exit 1 if anything did
    python -m scripts.mcp_contract --update   # rewrite the snapshot, then add a changelog entry for the printed version

No database, no network, no model.
"""
from __future__ import annotations

import argparse
import sys

from pmo_agents import mcp_contract as mc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="write the live contract to the committed snapshot")
    args = parser.parse_args(argv)

    live = mc.live_snapshot()
    committed = mc.load_committed()
    diff = mc.compare(committed, live)
    version = mc.contract_version(live)
    in_sync = committed is not None and mc.canonical(committed) == mc.canonical(live)

    print(f"{len(live['tools'])} tools; contract version {version}")
    for line in diff.lines():
        print("  " + line)

    if args.update:
        mc.SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        mc.SNAPSHOT_PATH.write_text(mc.canonical(live), encoding="utf-8", newline="\n")
        print(f"Wrote {mc.SNAPSHOT_PATH.relative_to(mc.REPO_ROOT)}.")
        if not mc.changelog_mentions(version):
            print(f"Now add a `{version}` entry ({diff.level}) to {mc.CHANGELOG_PATH.relative_to(mc.REPO_ROOT)}.")
        return 0

    if not in_sync:
        print(f"The tools differ from the committed snapshot ({diff.level}). Run with --update and add a changelog entry.")
        return 1
    if not mc.changelog_mentions(version):
        print(f"The changelog has no entry for `{version}`.")
        return 1
    print("Snapshot and changelog are current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
