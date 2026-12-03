"""Offline unit tests for marketplace discovery preflight; no live HTTP requests."""
import json
from unittest.mock import patch
import unittest

from scripts.marketplace_mcp_preflight import preflight


class MarketplacePreflightTests(unittest.TestCase):
    def test_good_discovery(self):
        metadata = json.dumps({"resource": "https://app.ondatrace.com/mcp", "authorization_servers": ["https://app.ondatrace.com"]}).encode()
        with patch("scripts.marketplace_mcp_preflight.fetch", side_effect=[
            (200, {"Content-Type": "application/json"}, metadata),
            (401, {}, b""),
        ]):
            result = preflight("https://app.ondatrace.com")
        self.assertTrue(result["pass"])
        self.assertEqual(len(result["checks"]), 4)

    def test_other_resource_fails_closed(self):
        metadata = json.dumps({"resource": "https://other.example/mcp", "authorization_servers": ["https://app.ondatrace.com"]}).encode()
        with patch("scripts.marketplace_mcp_preflight.fetch", side_effect=[
            (200, {}, metadata), (401, {}, b""),
        ]):
            self.assertFalse(preflight("https://app.ondatrace.com")["pass"])

    def test_pilot_paused_is_not_marked_pass(self):
        metadata = json.dumps({"resource": "https://app.ondatrace.com/mcp", "authorization_servers": ["https://app.ondatrace.com"]}).encode()
        with patch("scripts.marketplace_mcp_preflight.fetch", side_effect=[
            (200, {}, metadata), (404, {}, b""),
        ]):
            self.assertFalse(preflight("https://app.ondatrace.com")["pass"])

    def test_no_http_on_invalid_url(self):
        with patch("scripts.marketplace_mcp_preflight.fetch") as mocked:
            for url in ("http://app.ondatrace.com", "https://user:pass@app.ondatrace.com", "https://app.ondatrace.com/mcp", "https://app.ondatrace.com/?key=abc"):
                with self.assertRaises(ValueError):
                    preflight(url)
            mocked.assert_not_called()

    def test_network_errors_are_failures(self):
        with patch("scripts.marketplace_mcp_preflight.fetch", side_effect=OSError("redacted secret")):
            result = preflight("https://app.ondatrace.com")
        self.assertFalse(result["pass"])
        self.assertNotIn("redacted secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
