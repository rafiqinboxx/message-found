import unittest

from audience_intelligence.sampling import select_review_sample


def candidate(index, family, channel, rank, year, comments):
    return {
        "experiment_id": "experiment",
        "video_id": f"video-{index:03d}",
        "channel_id": channel,
        "channel_title": channel,
        "published_at": f"{year}-01-01T00:00:00Z",
        "comment_count": comments,
        "best_result_rank": rank,
        "search_family_ids": family,
    }


class SamplingTests(unittest.TestCase):
    def test_sample_is_deterministic_covers_families_and_leaves_review_blank(self):
        candidates = [
            candidate(i, f"family-{i % 6}", f"channel-{i % 15}", (i % 50) + 1, 2017 + i % 10, i * 40)
            for i in range(100)
        ]
        first = select_review_sample(candidates, 60, seed=42)
        second = select_review_sample(candidates, 60, seed=42)
        self.assertEqual([row["video_id"] for row in first], [row["video_id"] for row in second])
        self.assertEqual(len(first), 60)
        covered = {
            family.strip()
            for row in first
            for family in row["search_family_ids"].split("|")
        }
        self.assertEqual(covered, {f"family-{i}" for i in range(6)})
        for row in first:
            self.assertEqual(row["on_topic"], "")
            self.assertEqual(row["india_relevant"], "")
            self.assertEqual(row["english_relevant"], "")
            self.assertEqual(row["notes"], "")

    def test_returns_entire_universe_when_smaller_than_target(self):
        candidates = [candidate(i, "family-1", f"channel-{i}", i + 1, 2024, i) for i in range(5)]
        self.assertEqual(len(select_review_sample(candidates, 60, seed=1)), 5)


if __name__ == "__main__":
    unittest.main()
