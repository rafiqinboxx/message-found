from __future__ import annotations

import unittest

from audience_intelligence.synthesis_three_way_audit import (
    supported_only_metrics,
    three_way_theme_map,
    verify_baseline_fidelity,
)


class ThreeWaySynthesisAuditTests(unittest.TestCase):
    def test_supported_only_view_does_not_count_ambiguous(self):
        rows = [
            {"rle_id": "A", "verdict": "SUPPORTED"},
            {"rle_id": "A", "verdict": "AMBIGUOUS"},
            {"rle_id": "A", "verdict": "NOT_SUPPORTED"},
            {"rle_id": "B", "verdict": "SUPPORTED"},
            {"rle_id": "B", "verdict": "SUPPORTED"},
            {"rle_id": "B", "verdict": "SUPPORTED"},
        ]
        result = supported_only_metrics(["A", "B"], rows)
        self.assertEqual(result["supported_relationships_remaining"], 4)
        self.assertEqual(result["rles_retaining_at_least_2_supported"], 1)
        self.assertEqual(result["rles_retaining_at_least_3_supported"], 1)
        self.assertEqual(result["semantic_support_percent"], 66.67)

    def test_baseline_fidelity_detects_exact_id_difference(self):
        theme = {
            "theme_id": "B01", "title": "Title", "what_happens": "Claim",
            "underlying_tension": "Tension", "human_tension": "Human",
            "supporting_evidence_ids": ["AI-ONE"],
        }
        changed = {**theme, "supporting_evidence_ids": ["AI-TWO"]}
        result = verify_baseline_fidelity([theme], [changed])
        self.assertEqual(result[0]["field"], "supporting_evidence_ids")

    def test_theme_map_does_not_force_all_themes_into_matches(self):
        result = three_way_theme_map()
        self.assertTrue(result["only_notebooklm"])
        self.assertTrue(result["only_gemini"])
        self.assertTrue(result["only_sol"])
        self.assertEqual(result["notebooklm_and_gemini"], [])


if __name__ == "__main__":
    unittest.main()
