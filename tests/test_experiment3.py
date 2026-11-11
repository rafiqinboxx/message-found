import unittest

from audience_intelligence.experiment3_pipeline import clean_comments, stable_evidence_id, stratified_review_sample
from audience_intelligence.experiment3_selection import select_validation_videos


def source_row(index, channel, title, labels, families, comments=150):
    return {
        "relevance_gate_pass": "True",
        "experiment2b_rank": str(index),
        "rank_score": "80",
        "video_id": f"video-{index}",
        "video_url": f"https://www.youtube.com/watch?v=video-{index}",
        "title": title,
        "description": title,
        "tags": "",
        "family_names": "",
        "content_format_labels": labels,
        "family_ids": families,
        "channel_id": channel,
        "channel_title": channel,
        "comment_count": str(comments),
    }


class Experiment3Tests(unittest.TestCase):
    def test_evidence_id_is_stable(self):
        self.assertEqual(stable_evidence_id("comment-1"), stable_evidence_id("comment-1"))
        self.assertNotEqual(stable_evidence_id("comment-1"), stable_evidence_id("comment-2"))

    def test_cleaning_flags_without_changing_comment_text(self):
        rows = [
            {"evidence_id": "a", "comment_text": "I lost 10 kg"},
            {"evidence_id": "b", "comment_text": "I lost 10 kg"},
            {"evidence_id": "c", "comment_text": "https://example.com"},
            {"evidence_id": "d", "comment_text": "🔥🔥"},
        ]
        cleaned = clean_comments(rows)
        self.assertEqual(cleaned[1]["comment_text"], "I lost 10 kg")
        self.assertTrue(cleaned[1]["is_exact_duplicate"])
        self.assertTrue(cleaned[2]["is_url_only"])
        self.assertFalse(cleaned[3]["has_meaningful_text"])

    def test_balanced_review_sampling_is_deterministic(self):
        selected = [
            {"video_id": "v1", "selection_stratum": "a", "selection_subtopic": "a"},
            {"video_id": "v2", "selection_stratum": "b", "selection_subtopic": "b"},
        ]
        cleaned = []
        for video_id in ("v1", "v2"):
            for index in range(10):
                cleaned.append({"eligible_for_review": True, "video_id": video_id, "evidence_id": f"{video_id}-{index}", "comment_text": "text", "video_url": "url", "video_title": "title", "video_channel": "channel", "comment_published_at": "date", "like_count": 0})
        first = stratified_review_sample(cleaned, selected, 10, 7)
        second = stratified_review_sample(cleaned, selected, 10, 7)
        self.assertEqual([row["evidence_id"] for row in first], [row["evidence_id"] for row in second])
        self.assertEqual(sum(row["video_id"] == "v1" for row in first), 5)


if __name__ == "__main__":
    unittest.main()
