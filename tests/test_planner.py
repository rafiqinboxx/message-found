import json
import tempfile
import unittest
from pathlib import Path

from audience_intelligence.config import ResearchBrief
from audience_intelligence.errors import PlannerError
from audience_intelligence.planner import StaticFilePlanner, create_planner


def family(family_id, query):
    return {
        "family_id": family_id,
        "name": f"Name {family_id}",
        "category": "journey",
        "angle": "First-person experience",
        "rationale": "Surface lived-experience videos",
        "query": query,
    }


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.brief = ResearchBrief(
            brand="Example",
            topic="A consumer problem",
            objective="Understand lived experience",
            geography="India",
            language="English",
            source="YouTube",
        )
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def write_angles(self, payload):
        path = Path(self.directory.name) / "angles.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_static_planner_loads_exact_pm_file_and_records_provenance(self):
        path = self.write_angles(
            {
                "schema_version": 1,
                "generated_by": "PM team",
                "search_families": [family("family-01", "first query"), family("family-02", "second query")],
            }
        )
        planner = create_planner("static_file", path)
        result = planner.generate(self.brief, 2)

        self.assertIsInstance(planner, StaticFilePlanner)
        self.assertEqual([item.query for item in result.families], ["first query", "second query"])
        self.assertEqual(result.planner_type, "static_file")
        self.assertEqual(result.source_identifier, str(path))
        self.assertEqual(len(result.source_sha256), 64)
        self.assertEqual(result.source_metadata["generated_by"], "PM team")

    def test_static_planner_requires_exact_configured_family_count(self):
        path = self.write_angles({"search_families": []})
        with self.assertRaisesRegex(PlannerError, "returned 0 families; expected 18"):
            StaticFilePlanner(path).generate(self.brief, 18)

    def test_static_planner_rejects_duplicate_queries(self):
        path = self.write_angles(
            {"search_families": [family("family-01", "same query"), family("family-02", "same query")]}
        )
        with self.assertRaisesRegex(PlannerError, "duplicate query"):
            StaticFilePlanner(path).generate(self.brief, 2)

    def test_factory_rejects_unconfigured_planner_type(self):
        with self.assertRaisesRegex(PlannerError, "supports static_file"):
            create_planner("future_llm", Path("unused.json"))


if __name__ == "__main__":
    unittest.main()
