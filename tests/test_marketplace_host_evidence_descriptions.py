"""Guard MCP assistant guidance against accidentally sharing private host connector data.

The MCP tool descriptions are model-facing, so a regression can steer the host
toward organization-visible add_signal even when the private API remains safe.
These are static contract guards; live host acceptance and server authorization
tests are still required.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest


SERVER_FILE = Path(__file__).resolve().parents[1] / "src" / "pmo_agents" / "mcp_server.py"


def tool_doc(function_name: str) -> str:
    tree = ast.parse(SERVER_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name:
            return ast.get_docstring(node) or ""
    raise AssertionError(f"Tool function {function_name} is missing")


class MarketplaceHostEvidenceDescriptionTests(unittest.TestCase):
    def test_shared_signal_warns_against_private_host_content(self):
        desc = tool_doc("_add_signal").lower()
        for required in ("organization", "everyone", "private", "submit_host_evidence",
                         "claude", "chatgpt", "consent"):
            self.assertIn(required, desc)

    def test_private_handoff_describes_consent_and_no_shared_findings(self):
        desc = tool_doc("_submit_host_evidence").lower()
        for required in ("ask the person", "privately", "not added", "no external source"):
            self.assertIn(required, desc)

    def test_private_list_and_delete_retain_authorization_qualifiers(self):
        list_doc = tool_doc("_list_host_evidence").lower()
        delete_doc = tool_doc("_delete_host_evidence").lower()
        self.assertIn("current", list_doc)
        self.assertIn("project access", list_doc)
        self.assertIn("their own", delete_doc)
        self.assertIn("only when the person asks", delete_doc)


if __name__ == "__main__":
    unittest.main()
