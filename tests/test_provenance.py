import unittest
from pmo_agents.provenance import source_url


class ProvenanceTests(unittest.TestCase):
    def test_only_safe_web_links_are_exposed(self):
        for url in ('https://example.com/path?context=123', 'http://example.com/source'):
            self.assertEqual(source_url(url), url)
        for url in ('javascript:alert(1)', '//example.com', 'https://user:password@example.com',
                    'https://example.com/?access_token=secret', 'https://example.com/\nsecret',
                    'https://example.com:bad/path', 'https://example.com\\@elsewhere.com', None):
            self.assertIsNone(source_url(url))


if __name__ == '__main__':
    unittest.main()
