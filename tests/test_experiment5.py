import unittest

from audience_intelligence.experiment4_openai import OpenAIClassifierError
from audience_intelligence.experiment5_classifier import Experiment5TerraClassifier, PAIN_SIGNAL_TYPES
from audience_intelligence.experiment5_pipeline import ANCHORS, _cost_projection, _merge, _summary, _video_results


class Experiment5Tests(unittest.TestCase):
    def test_anchor_gate_has_exactly_fifteen_cases(self):
        self.assertEqual(len(ANCHORS), 15)
        self.assertEqual(sum(expected == "PRIMARY_PAIN_SIGNAL" for _, expected, _ in ANCHORS), 9)
        self.assertEqual(sum(expected == "SECONDARY_JOURNEY_OUTCOME" for _, expected, _ in ANCHORS), 3)
        self.assertEqual(sum(expected == "LOW_VALUE" for _, expected, _ in ANCHORS), 3)

    def test_classifier_enforces_pain_type_dependency(self):
        classifier = object.__new__(Experiment5TerraClassifier)
        classifier._validate_classification_row({"creative_signal_class": "PRIMARY_PAIN_SIGNAL", "pain_signal_types": ["regain"]})
        with self.assertRaises(OpenAIClassifierError):
            classifier._validate_classification_row({"creative_signal_class": "PRIMARY_PAIN_SIGNAL", "pain_signal_types": []})
        with self.assertRaises(OpenAIClassifierError):
            classifier._validate_classification_row({"creative_signal_class": "LOW_VALUE", "pain_signal_types": ["regain"]})

    def test_cost_projection_scales_anchor_observation(self):
        projection = _cost_projection({"estimated_cost_usd": 0.015}, 1144)
        self.assertAlmostEqual(projection["projected_total_experiment5_cost_usd"], 0.015 + 0.015 * 1144 / 15)

    def test_merge_preserves_comment_and_orders_pain_types(self):
        source = {"comment_text": "raw  text 😊", "evidence_id": "e1"}
        result = {
            "creative_signal_class": "PRIMARY_PAIN_SIGNAL",
            "pain_signal_types": ["regain", "failed_attempt"],
            "reason_short": "Repeated attempts ended in regain.",
        }
        merged = _merge(source, result)
        self.assertEqual(merged["comment_text"], source["comment_text"])
        expected = [pain_type for pain_type in PAIN_SIGNAL_TYPES if pain_type in {"regain", "failed_attempt"}]
        self.assertEqual(merged["pain_signal_types"], " | ".join(expected))

    def test_video_results_and_summary_reconcile(self):
        rows = [
            {"evidence_id": "e1", "video_id": "v1", "video_url": "u1", "video_title": "t1", "video_channel": "c1", "probe_content_type": "journey", "creative_signal_class": "PRIMARY_PAIN_SIGNAL", "pain_signal_types": "regain"},
            {"evidence_id": "e2", "video_id": "v1", "video_url": "u1", "video_title": "t1", "video_channel": "c1", "probe_content_type": "journey", "creative_signal_class": "SECONDARY_JOURNEY_OUTCOME", "pain_signal_types": ""},
            {"evidence_id": "e3", "video_id": "v2", "video_url": "u2", "video_title": "t2", "video_channel": "c2", "probe_content_type": "podcast", "creative_signal_class": "LOW_VALUE", "pain_signal_types": ""},
        ]
        videos = _video_results(rows)
        summary = _summary(rows, videos)
        self.assertEqual(videos[0]["video_id"], "v1")
        self.assertEqual(summary["classification_distribution"]["PRIMARY_PAIN_SIGNAL"]["count"], 1)
        self.assertEqual(summary["video_primary_signal_distribution"]["at_least_1_primary"], 1)


if __name__ == "__main__":
    unittest.main()
