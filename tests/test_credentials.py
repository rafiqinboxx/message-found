import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from audience_intelligence.cli import main
from audience_intelligence.environment import require_credentials
from audience_intelligence.errors import CredentialError


class CredentialTests(unittest.TestCase):
    def test_youtube_is_the_only_required_credential(self):
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": "youtube-test-key"}, clear=True):
            self.assertEqual(
                require_credentials(("YOUTUBE_API_KEY",)),
                {"YOUTUBE_API_KEY": "youtube-test-key"},
            )

    def test_missing_credential_message_names_only_youtube(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(CredentialError) as caught:
                require_credentials(("YOUTUBE_API_KEY",))
        self.assertIn("YOUTUBE_API_KEY", str(caught.exception))
        self.assertNotIn("OPENAI", str(caught.exception))

    def test_cli_check_validates_static_file_without_calling_youtube(self):
        with tempfile.TemporaryDirectory() as directory_name:
            directory = Path(directory_name)
            angles_path = directory / "angles.json"
            angles_path.write_text(
                json.dumps(
                    {
                        "search_families": [
                            {
                                "family_id": "family-01",
                                "name": "Journey",
                                "category": "journey",
                                "angle": "First-person experience",
                                "rationale": "Find lived experience",
                                "query": "exact PM query",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            config_path = directory / "experiment.json"
            config_path.write_text(
                json.dumps(
                    {
                        "experiment_id": "test",
                        "brief": {
                            "brand": "Brand",
                            "topic": "Topic",
                            "objective": "Objective",
                            "geography": "India",
                            "language": "English",
                            "source": "YouTube",
                        },
                        "planning": {
                            "type": "static_file",
                            "search_angles_file": "angles.json",
                            "target_search_families": 1,
                        },
                    }
                ),
                encoding="utf-8",
            )
            env_path = directory / ".env"
            env_path.write_text("YOUTUBE_API_KEY=youtube-test-key\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=True), redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
                exit_code = main(
                    ["--config", str(config_path), "--env-file", str(env_path), "--check"]
                )
            self.assertEqual(exit_code, 0)
            self.assertIn("1 search families loaded", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
