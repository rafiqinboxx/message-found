import csv
import tempfile
import unittest
from pathlib import Path

from audience_intelligence.discovery import (
    CANDIDATE_COLUMNS,
    MATCH_COLUMNS,
    REVIEW_COLUMNS,
    add_experiment_id,
    deduplicate_candidates,
)
from audience_intelligence.output import write_csv


def match(family_id, family_name, query, rank, video_id="video-1"):
    return {
        "family_id": family_id,
        "family_name": family_name,
        "family_category": "journey",
        "query": query,
        "rank": rank,
        "video_id": video_id,
        "result_title": "A lived experience",
        "result_channel_id": "channel-1",
        "result_channel_title": "Person One",
        "result_published_at": "2024-01-02T00:00:00Z",
        "fetch_timestamp": "2026-08-13T00:00:00Z",
    }


class DiscoveryTests(unittest.TestCase):
    def test_deduplicates_by_video_id_and_preserves_origins(self):
        matches = [
            match("family-01", "First angle", "first query", 9),
            match("family-02", "Second angle", "second query", 3),
        ]
        details = {
            "video-1": {
                "title": "Detailed title",
                "description": "Description",
                "channel_id": "channel-1",
                "channel_title": "Person One",
                "published_at": "2024-01-02T00:00:00Z",
                "duration_iso8601": "PT8M",
                "view_count": 100,
                "comment_count": 12,
                "metadata_fetch_timestamp": "2026-08-13T00:01:00Z",
            }
        }
        candidates = deduplicate_candidates(matches, details, "experiment")
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["search_family_count"], 2)
        self.assertEqual(candidate["query_appearance_count"], 2)
        self.assertEqual(candidate["search_family_ids"], "family-01 | family-02")
        self.assertEqual(candidate["search_queries"], "first query | second query")
        self.assertEqual(candidate["best_result_rank"], 3)

    def test_match_and_candidate_output_schema_is_stable(self):
        self.assertEqual(MATCH_COLUMNS[0:3], ["experiment_id", "family_id", "family_name"])
        self.assertIn("search_family_ids", CANDIDATE_COLUMNS)
        self.assertEqual(
            REVIEW_COLUMNS[-4:],
            ["on_topic", "india_relevant", "english_relevant", "notes"],
        )

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "matches.csv"
        rows = add_experiment_id([match("f1", "Name", "query", 1)], "experiment")
        write_csv(path, rows, MATCH_COLUMNS)
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(reader.fieldnames, MATCH_COLUMNS)
            self.assertEqual(next(reader)["video_id"], "video-1")


if __name__ == "__main__":
    unittest.main()
