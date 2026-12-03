"""Re-encrypts everything stored with an old ENCRYPTION_KEY using the current one.

Steps (docs/security/encryption-key-rotation.md has the full walkthrough):
  1. Set ENCRYPTION_KEY_PREVIOUS to the old key and ENCRYPTION_KEY to a new one, on web and worker.
  2. Run this without --apply to see what it would change, then with --apply.
  3. When a run reports nothing left on an old key, remove ENCRYPTION_KEY_PREVIOUS.

Prints table and column names and counts only, never values.

Usage:
    python -m scripts.rotate_encryption_key            # report only
    python -m scripts.rotate_encryption_key --apply    # re-encrypt and commit
"""

from __future__ import annotations

import argparse
import sys

from pmo_agents.config import settings
from pmo_agents.db import get_conn
from pmo_agents.encryption import encryption_key_problem, previous_keys
from pmo_agents.key_rotation import rotate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the changes (default: report only)")
    args = parser.parse_args(argv)

    problem = encryption_key_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    old = previous_keys()
    if settings.encryption_key in old:
        print("ENCRYPTION_KEY_PREVIOUS includes the current ENCRYPTION_KEY. Set a new ENCRYPTION_KEY first.",
              file=sys.stderr)
        return 2
    if not old:
        print("ENCRYPTION_KEY_PREVIOUS isn't set, so this only checks that everything reads with the current key.")

    with get_conn() as conn:
        report = rotate(conn, settings.encryption_key, old, apply=args.apply)
        if args.apply:
            conn.commit()
        else:
            conn.rollback()

    verb = "Re-encrypted" if args.apply else "Would re-encrypt"
    for c in report.columns:
        print(f"{c.table}.{c.column}: {verb.lower()} {c.rotated}, already on the new key {c.already_current}, "
              f"unreadable {c.unreadable}, changed during the run {c.changed_meanwhile}")
    print(f"{verb} {report.total('rotated')} value(s). Already on the new key: {report.total('already_current')}. "
          f"Unreadable with any key: {report.total('unreadable')}. Changed during the run: "
          f"{report.total('changed_meanwhile')}.")
    if args.apply and report.total("changed_meanwhile") == 0 and report.total("unreadable") == 0:
        print("Nothing is left on an old key. You can remove ENCRYPTION_KEY_PREVIOUS.")
    elif args.apply and report.total("changed_meanwhile"):
        print("Some rows changed while this ran. Run it again with --apply.")
    return 1 if report.total("unreadable") else 0


if __name__ == "__main__":
    sys.exit(main())
