import unittest

from audience_intelligence.experiment4b_pipeline import ANCHORS, _cost_projection, _merge_v2, _richness


class Experiment4BTests(unittest.TestCase):
    def test_anchor_count_and_expected_dependency(self):
        self.assertEqual(len(ANCHORS), 15)
        for _, personal, useful in ANCHORS:
            if personal == "No":
                self.assertEqual(useful, "Not evaluated")
            else:
                self.assertIn(useful, {"Yes", "No"})

    def test_cost_projection_scales_anchor_observation(self):
        projection = _cost_projection({"estimated_cost_usd": 0.015}, 1293)
        self.assertAlmostEqual(projection["projected_total_experiment4b_cost_usd"], 0.015 + 0.015 * 1293 / 15)

    def test_merge_preserves_luna_and_adds_terra(self):
        source = {
            "ai_personal_experience_present": "Yes", "ai_useful_for_analysis": "Yes",
            "experience_bearing_question": "False", "useful_experience_bearing_question": "False",
        }
        result = {"personal_experience_present": "No", "useful_for_analysis": "Not evaluated", "contains_question": False, "reason_short": "No weight evidence."}
        merged = _merge_v2(source, result)
        self.assertEqual(merged["ai_personal_experience_present"], "Yes")
        self.assertEqual(merged["terra_personal_experience_present"], "No")
        self.assertTrue(merged["personal_changed_from_luna"])

    def test_richness_marks_substantial_change(self):
        rows = []
        for index in range(5):
            rows.append({
                "video_id": "v", "video_url": "url", "video_title": "title", "video_channel": "channel",
                "probe_content_type": "type", "evidence_id": f"e{index}",
                "ai_personal_experience_present": "Yes", "terra_personal_experience_present": "No",
                "ai_useful_for_analysis": "Yes", "terra_useful_for_analysis": "Not evaluated",
                "experience_bearing_question": "False", "experience_bearing_question_v2": False,
                "useful_experience_bearing_question": "False", "useful_experience_bearing_question_v2": False,
            })
        result = _richness(rows, {"minimum_absolute_useful_count_delta": 3, "minimum_absolute_useful_rate_delta": 0.15})[0]
        self.assertTrue(result["substantial_richness_change"])
        self.assertEqual(result["useful_count_delta"], -5)


if __name__ == "__main__":
    unittest.main()
