"""Minimal smoke test for a hosted Ondatrace pilot.

Usage:
    python scripts/pilot_smoke.py https://your-ondatrace-domain.example

Checks only public, non-destructive endpoints. It does not need or print credentials.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


def _get(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "ondatrace-pilot-smoke/1"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.status, response.read().decode("utf-8", errors="replace")


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/pilot_smoke.py https://your-ondatrace-domain.example")
        return 2

    base = sys.argv[1].rstrip("/")
    failures: list[str] = []

    try:
        status, body = _get(base + "/healthz")
        payload = json.loads(body)
        if status == 200 and payload.get("status") == "ok":
            print("[PASS] Web process and database are reachable.")
        else:
            failures.append("health endpoint did not return the expected response")
            print("[FAIL] Unexpected /healthz response.")
    except Exception as exc:
        failures.append("health endpoint failed")
        print(f"[FAIL] /healthz: {type(exc).__name__}: {exc}")

    try:
        status, body = _get(base + "/login")
        if status == 200 and "Log in" in body and "invite-only" in body:
            print("[PASS] Invite-only login page is reachable.")
        else:
            failures.append("login page did not match the pilot experience")
            print("[FAIL] /login did not match the expected pilot page.")
    except urllib.error.HTTPError as exc:
        failures.append("login page returned an HTTP error")
        print(f"[FAIL] /login: HTTP {exc.code}")
    except Exception as exc:
        failures.append("login page failed")
        print(f"[FAIL] /login: {type(exc).__name__}: {exc}")

    if failures:
        print(f"\nPilot smoke FAILED with {len(failures)} blocking item(s).")
        return 1

    print("\nPilot smoke PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
