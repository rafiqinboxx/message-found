import json
import tempfile
import unittest
from pathlib import Path

from audience_intelligence.config import load_config
from audience_intelligence.errors import ConfigError


VALID_CONFIG = {
    "experiment_id": "test-experiment",
    "brief": {
        "brand": "Example",
        "topic": "A consumer problem",
        "objective": "Understand lived experience",
        "geography": "India",
        "language": "English",
        "source": "YouTube",
    },
}


class ConfigTests(unittest.TestCase):
    def write_config(self, payload):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "experiment.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_loads_brief_and_applies_defaults(self):
        config = load_config(self.write_config(VALID_CONFIG))
        self.assertEqual(config.brief.geography, "India")
        self.assertEqual(config.planning["type"], "static_file")
        self.assertEqual(
            config.search_angles_path,
            config.config_dir / "search_angles_weight_loss.json",
        )
        self.assertEqual(config.planning["target_search_families"], 18)
        self.assertEqual(config.youtube["max_results_per_query"], 50)
        self.assertEqual(config.review["sample_size"], 60)

    def test_rejects_secret_like_config_fields(self):
        payload = dict(VALID_CONFIG)
        payload["youtube"] = {"api_key": "must-not-live-here"}
        with self.assertRaisesRegex(ConfigError, "environment variables"):
            load_config(self.write_config(payload))

    def test_rejects_non_youtube_source_for_this_handoff(self):
        payload = json.loads(json.dumps(VALID_CONFIG))
        payload["brief"]["source"] = "Reddit"
        with self.assertRaisesRegex(ConfigError, "YouTube only"):
            load_config(self.write_config(payload))


if __name__ == "__main__":
    unittest.main()
