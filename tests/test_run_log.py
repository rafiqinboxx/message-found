import unittest

from audience_intelligence.config import ExperimentConfig, ResearchBrief
from audience_intelligence.pipeline import initial_run_log


class RunLogTests(unittest.TestCase):
    def test_initial_metadata_has_stable_auditable_fields_and_no_secrets(self):
        config = ExperimentConfig(
            experiment_id="experiment",
            brief=ResearchBrief("Brand", "Topic", "Objective", "India", "English", "YouTube"),
            planning={
                "type": "static_file",
                "search_angles_file": "angles.json",
                "target_search_families": 18,
            },
            youtube={"region_code": "IN", "relevance_language": "en"},
            review={"sample_size": 60, "random_seed": 42},
        )
        log = initial_run_log(config, "2026-08-13T00:00:00Z")
        self.assertEqual(log["experiment_id"], "experiment")
        self.assertEqual(log["started_at"], "2026-08-13T00:00:00Z")
        self.assertEqual(log["planner"]["type"], "static_file")
        self.assertEqual(log["planner"]["source_file"], "angles.json")
        self.assertIsNone(log["planner"]["source_sha256"])
        self.assertNotIn("api_key", str(log).lower())
        self.assertEqual(log["api_failures"], [])


if __name__ == "__main__":
    unittest.main()
