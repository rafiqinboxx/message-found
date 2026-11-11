import unittest
from pathlib import Path

from audience_intelligence.experiment2_config import (
    load_core_angles,
    load_experiment2_config,
)
from audience_intelligence.experiment2_models import REVIEW_COLUMNS, SearchSpec
from audience_intelligence.experiment2_pipeline import build_search_specs
from audience_intelligence.experiment2_ranking import (
    build_candidates,
    parse_iso8601_duration,
    rank_candidates,
    select_review_sample,
)
from audience_intelligence.experiment2_youtube import Experiment2YouTubeClient


class FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"items": []}


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        return FakeResponse()


def match(video_id="video-1", family_id="angle-01", source_type="core_angle"):
    return {
        "search_id": "primary-core-angle-01-medium",
        "query_group": "core_pm_approved",
        "source_type": source_type,
        "family_id": family_id,
        "family_name": "General difficulty losing weight",
        "query": "difficulty losing weight India",
        "discovery_window": "primary_last_12_months",
        "published_after": "2025-08-15T00:00:00Z",
        "published_before": "2026-08-16T00:00:00Z",
        "duration_filter": "medium",
        "rank_within_search": 5,
        "video_id": video_id,
        "result_title": "My weight loss journey",
        "result_channel_id": "channel-1",
        "result_channel_title": "Channel",
        "result_published_at": "2026-07-01T00:00:00Z",
        "fetch_timestamp": "2026-08-15T00:00:00Z",
    }


def details(duration="PT10M", comments=20):
    return {
        "video-1": {
            "video_id": "video-1",
            "title": "My weight loss journey",
            "description": "A personal experience with sustainable weight management.",
            "channel_id": "channel-1",
            "channel_title": "Channel",
            "published_at": "2026-07-01T00:00:00Z",
            "tags": ["weight loss"],
            "default_language": "",
            "default_audio_language": "hi",
            "duration_iso8601": duration,
            "view_count": 10000,
            "comment_count": comments,
            "metadata_fetch_timestamp": "2026-08-15T00:00:00Z",
        }
    }


def channels(country="IN"):
    return {
        "channel-1": {
            "channel_id": "channel-1",
            "channel_title": "Channel",
            "channel_description": "Creator conversations",
            "channel_country": country,
            "subscriber_count": 100000,
            "hidden_subscriber_count": False,
            "channel_view_count": 1000000,
            "channel_video_count": 200,
            "uploads_playlist_id": "uploads",
            "metadata_fetch_timestamp": "2026-08-15T00:00:00Z",
        }
    }


class Experiment2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_experiment2_config(Path("config/experiment_02.json"))
        cls.families, _, _ = load_core_angles(cls.config)

    def test_search_plan_keeps_18_core_angles_and_separate_supplementary_queries(self):
        primary = build_search_specs(
            self.config, self.families, "primary_window", include_supplementary=True
        )
        backfill = build_search_specs(
            self.config, self.families, "backfill_window", include_supplementary=False
        )
        self.assertEqual(len(self.families), 18)
        self.assertEqual(len(primary), 42)
        self.assertEqual(len([spec for spec in primary if spec.source_type == "core_angle"]), 36)
        self.assertEqual(len([spec for spec in primary if spec.source_type == "supplementary"]), 6)
        self.assertEqual(len(backfill), 36)
        self.assertEqual({spec.duration_filter for spec in primary[:36]}, {"medium", "long"})

    def test_search_uses_date_and_duration_filters_without_language_filter(self):
        session = FakeSession()
        client = Experiment2YouTubeClient(
            api_key="test-key",
            region_code="IN",
            order="relevance",
            safe_search="moderate",
            max_results=50,
            max_retries=0,
            session=session,
        )
        spec = SearchSpec(
            "search-1",
            "core_pm_approved",
            "core_angle",
            "angle-01",
            "Angle",
            "query India",
            "primary_last_12_months",
            "2025-08-15T00:00:00Z",
            "2026-08-16T00:00:00Z",
            "medium",
        )
        client.search_spec(spec)
        params = session.calls[0][1]
        self.assertEqual(params["videoDuration"], "medium")
        self.assertEqual(params["publishedAfter"], "2025-08-15T00:00:00Z")
        self.assertEqual(params["publishedBefore"], "2026-08-16T00:00:00Z")
        self.assertEqual(params["regionCode"], "IN")
        self.assertNotIn("relevanceLanguage", params)

    def test_duration_parser_handles_medium_and_long_video_values(self):
        self.assertEqual(parse_iso8601_duration("PT4M30S"), 270)
        self.assertEqual(parse_iso8601_duration("PT1H2M3S"), 3723)

    def test_candidate_scoring_uses_explicit_channel_country_and_is_transparent(self):
        candidates = build_candidates(
            [match()],
            details(),
            channels("IN"),
            "experiment-2",
            self.config.eligibility,
            self.config.ranking,
            280,
        )
        candidate = candidates[0]
        self.assertTrue(candidate["explicit_india_signal"])
        self.assertIn("channel_country=IN", candidate["india_signals"])
        self.assertEqual(candidate["default_audio_language"], "hi")
        self.assertTrue(candidate["eligible_for_ranked_universe"])
        self.assertEqual(candidate["rank_score"], 72)
        self.assertIn("india=17", candidate["score_breakdown"])

    def test_missing_channel_country_is_unknown_not_foreign(self):
        candidates = build_candidates(
            [match()],
            details(),
            channels(""),
            "experiment-2",
            self.config.eligibility,
            self.config.ranking,
            280,
        )
        candidate = candidates[0]
        self.assertEqual(candidate["channel_country"], "unknown")
        self.assertEqual(candidate["india_signal_level"], "search-origin-only")
        self.assertFalse(candidate["explicit_india_signal"])

    def test_under_five_minutes_is_excluded_from_ranked_universe(self):
        candidates = build_candidates(
            [match()],
            details(duration="PT4M30S"),
            channels(),
            "experiment-2",
            self.config.eligibility,
            self.config.ranking,
            280,
        )
        self.assertFalse(candidates[0]["eligible_for_ranked_universe"])
        self.assertIn("shorts_or_very_short", candidates[0]["exclusion_reasons"])
        self.assertEqual(rank_candidates(candidates), [])

    def test_review_sample_has_short_preview_canonical_url_and_blank_qc_fields(self):
        candidates = build_candidates(
            [match()],
            details(),
            channels(),
            "experiment-2",
            self.config.eligibility,
            self.config.ranking,
            40,
        )
        ranked = rank_candidates(candidates)
        review = select_review_sample(ranked, ["angle-01"], [], 1, 2)
        row = review[0]
        self.assertLessEqual(len(row["description_preview"]), 40)
        self.assertEqual(row["video_url"], "https://www.youtube.com/watch?v=video-1")
        self.assertEqual(row["on_topic"], "")
        self.assertEqual(row["india_relevant"], "")
        self.assertEqual(row["notes"], "")
        self.assertNotIn("description", REVIEW_COLUMNS)


if __name__ == "__main__":
    unittest.main()
