import unittest

from audience_intelligence.youtube import YouTubeClient


class YouTubeSecurityTests(unittest.TestCase):
    def test_http_error_messages_redact_the_api_key(self):
        client = YouTubeClient(
            api_key="sensitive-test-value",
            region_code="IN",
            relevance_language="en",
        )
        safe = client._safe_error_message(
            "request failed: https://example.test/search?key=sensitive-test-value"
        )
        self.assertNotIn("sensitive-test-value", safe)
        self.assertIn("[REDACTED]", safe)


if __name__ == "__main__":
    unittest.main()
