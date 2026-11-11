import unittest

from audience_intelligence.experiment4_openai import estimate_cost
from audience_intelligence.experiment4_pipeline import calibration_metrics
from audience_intelligence.experiment4_selection import select_probe_videos


class Experiment4Tests(unittest.TestCase):
    def test_cost_uses_cached_discount(self):
        cost = estimate_cost(1000, 400, 200, {"input": 0.2, "cached_input": 0.02, "output": 1.2})
        self.assertAlmostEqual(cost, (600 * 0.2 + 400 * 0.02 + 200 * 1.2) / 1_000_000)

    def test_calibration_gate(self):
        rows = []
        for index in range(8):
            human = "Yes" if index < 4 else "No"
            ai = human if index != 3 else "No"
            rows.append({
                "lived_experience_relevant": human,
                "ai_personal_experience_present": ai,
                "ai_useful_for_analysis": "No" if ai == "Yes" else "Not evaluated",
                "experience_bearing_question": False,
                "terse_or_broken_language_signal": False,
                "hinglish_or_romanised_hindi_signal": False,
                "indic_script_signal": False,
                "possible_over_inference": False,
                "personal_label_agreement": human == ai,
            })
        metrics = calibration_metrics(rows, {
            "minimum_personal_agreement": 0.75,
            "minimum_human_yes_recall": 0.6,
            "maximum_human_no_ai_yes_rate": 0.25,
            "maximum_invalid_useful_dependency_count": 0,
        })
        self.assertTrue(metrics["gate_passed"])
        self.assertEqual(metrics["human_yes_ai_no"], 1)

    def test_probe_selection_preserves_24_and_balances_to_60(self):
        content = [
            ("condition_specific", "PCOS weight loss journey", ""),
            ("struggle_failure_regain", "why weight loss fails", ""),
            ("personal_journey_transformation", "my weight loss journey", ""),
            ("podcast_interview_conversation", "weight loss discussion", "podcast"),
        ]
        source = []
        prior = []
        for index in range(80):
            content_type, title, labels = content[index % 4]
            source.append({
                "relevance_gate_pass": "True", "experiment2b_rank": str(index + 1),
                "video_id": f"v{index}", "video_url": f"https://www.youtube.com/watch?v=v{index}",
                "title": title, "description": "", "tags": "", "family_names": "",
                "content_format_labels": labels, "family_ids": f"angle-{index % 18:02d}",
                "channel_id": f"c{index}", "channel_title": f"channel {index}", "comment_count": "100",
            })
            if index < 24:
                prior.append({"video_id": f"v{index}", "selection_rank": str(index + 1), "selection_stratum": content_type})
        selected = select_probe_videos(source, prior, {
            "video_count": 60, "experiment3_video_count": 24, "maximum_videos_per_channel": 2,
            "target_per_content_type": 15, "preferred_existing_comment_count": 20,
        })
        self.assertEqual(len(selected), 60)
        self.assertEqual(sum(bool(row["included_from_experiment3"]) for row in selected), 24)
        self.assertEqual({row["probe_content_type"] for row in selected}, {item[0] for item in content})


if __name__ == "__main__":
    unittest.main()

