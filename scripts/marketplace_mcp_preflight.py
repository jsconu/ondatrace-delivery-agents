#!/usr/bin/env python3
"""Safe, unauthenticated MCP marketplace discovery preflight.

Checks only public OAuth discovery and the unauthenticated MCP boundary.
Never sends tokens, credentials, tool calls, or user/project/customer content.

Usage:
  python scripts/marketplace_mcp_preflight.py
  python scripts/marketplace_mcp_preflight.py --base-url https://staging.example.com
  python scripts/marketplace_mcp_preflight.py --json

Exit 0 = basic discovery passed; nonzero = one or more checks failed.
A successful run does NOT prove ChatGPT/Claude OAuth compatibility or pilot readiness.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request


def fetch(url: str, method: str = "GET", timeout: int = 12) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(
        url, method=method,
        headers={"Accept": "application/json", "User-Agent": "Ondatrace-marketplace-preflight/1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read(65536)


def preflight(base_url: str, timeout: int = 12) -> dict:
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("Require an HTTPS origin without path, credentials, query or fragment")
    origin = base_url.rstrip("/")
    resource = origin + "/mcp"
    checks = []
    def record(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    metadata_url = origin + "/.well-known/oauth-protected-resource/mcp"
    try:
        status, headers, payload = fetch(metadata_url, timeout=timeout)
        content_type = headers.get("Content-Type", headers.get("content-type", ""))
        try:
            metadata = json.loads(payload)
        except (UnicodeError, ValueError):
            metadata = None
        record("oauth_resource_discovery", status == 200 and isinstance(metadata, dict),
               f"HTTP {status}; JSON object: {isinstance(metadata, dict)}; Content-Type: {content_type}")
        if isinstance(metadata, dict):
            record("canonical_resource", metadata.get("resource") == resource,
                   "Matches expected HTTPS /mcp resource" if metadata.get("resource") == resource else "Resource missing or mismatched")
            issuers = metadata.get("authorization_servers")
            record("authorization_servers", isinstance(issuers, list) and bool(issuers) and all(
                isinstance(x, str) and urllib.parse.urlsplit(x).scheme == "https" for x in issuers
            ), "HTTPS issuer list present" if issuers else "No authorization_servers list")
        else:
            record("canonical_resource", False, "No readable resource metadata")
            record("authorization_servers", False, "No readable issuer list")
    except Exception as error:
        # Never include error bodies (they may reflect proxy internals).
        record("oauth_resource_discovery", False, f"Connection failed ({type(error).__name__})")
        record("canonical_resource", False, "Discovery unavailable")
        record("authorization_servers", False, "Discovery unavailable")

    # This deliberately does NOT send MCP initialize or a token. 401 = protected endpoint;
    # 404 may mean pilot gating; both need a real-host check and are not treated as full success.
    try:
        status, _, _ = fetch(resource, method="GET", timeout=timeout)
        record("mcp_http_boundary", status in (200, 400, 401, 405, 406),
               f"Unauthenticated GET returned HTTP {status}; host OAuth/tool validation still required")
    except Exception as error:
        record("mcp_http_boundary", False, f"Connection failed ({type(error).__name__})")
    return {"origin": origin, "resource": resource, "checks": checks, "pass": all(c["ok"] for c in checks)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://app.ondatrace.com")
    parser.add_argument("--timeout", type=int, default=12)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    try:
        result = preflight(args.base_url, timeout=args.timeout)
    except ValueError as error:
        parser.error(str(error))
    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        for check in result["checks"]:
            print(("[PASS] " if check["ok"] else "[FAIL] ") + check["name"] + ": " + check["detail"])
        print("Result: " + ("basic preflight passed (NOT host certification)" if result["pass"] else "investigate failures before host testing"))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
