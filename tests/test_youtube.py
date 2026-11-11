import unittest

from audience_intelligence.models import SearchFamily
from audience_intelligence.youtube import YouTubeClient


class FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {
            "items": [
                {
                    "id": {"videoId": "video-1"},
                    "snippet": {
                        "title": "A journey",
                        "channelId": "channel-1",
                        "channelTitle": "A person",
                        "publishedAt": "2024-01-01T00:00:00Z",
                    },
                }
            ]
        }


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        return FakeResponse()


class YouTubeTests(unittest.TestCase):
    def test_search_uses_official_video_region_language_and_relevance_parameters(self):
        session = FakeSession()
        client = YouTubeClient(
            api_key="test-key",
            region_code="IN",
            relevance_language="en",
            order="relevance",
            max_results=50,
            session=session,
        )
        family = SearchFamily("f1", "Journey", "journey", "angle", "why", "exact query")
        matches = client.search_family(family)

        self.assertEqual(len(matches), 1)
        url, params, timeout = session.calls[0]
        self.assertTrue(url.endswith("/search"))
        self.assertEqual(params["q"], "exact query")
        self.assertEqual(params["type"], "video")
        self.assertEqual(params["regionCode"], "IN")
        self.assertEqual(params["relevanceLanguage"], "en")
        self.assertEqual(params["order"], "relevance")
        self.assertEqual(params["maxResults"], 50)
        self.assertEqual(timeout, 30)


if __name__ == "__main__":
    unittest.main()
