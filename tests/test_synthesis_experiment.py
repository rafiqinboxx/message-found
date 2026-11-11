from __future__ import annotations

import csv
from pathlib import Path
import tempfile
import unittest

from audience_intelligence.production.provider_common import StructuredResponse
from audience_intelligence.synthesis_experiment import (
    apply_verification, load_evidence, parse_report_b, relation_items,
    run_experiment, synthesis_api_response_schema, synthesis_response_schema,
    validate_synthesis,
)
from audience_intelligence.synthesis_experiment_sol_cli import (
    projected_max_sol_synthesis_cost,
)


CORPUS = Path("tests/fixtures/synthesis_evidence.csv")
REPORT = Path("tests/fixtures/synthesis_themes.txt")


class FixtureTransport:
    def __init__(self, evidence):
        self.evidence = evidence
        self.requests = []

    def request(self, request):
        self.requests.append(request)
        ids = [row["evidence_id"] for row in self.evidence]
        if request.stage == "direct_rle_synthesis":
            rows = [{
                "rle_id": f"RLE-{index + 1:02d}", "title": f"Distinct lived pattern {index + 1}",
                "what_happens": "People describe a repeated concrete financial situation.",
                "underlying_tension": "Immediate obligations conflict with future security.",
                "human_tension": "They want safety while preserving agency.",
                "supporting_evidence_ids": ids[index * 4:index * 4 + 4],
                "representative_evidence_ids": ids[index * 4:index * 4 + 2],
                "contrasting_evidence_ids": [],
            } for index in range(8)]
        elif request.stage == "rle_evidence_verification":
            rows = [{"item_id": item["item_id"], "verdict": "SUPPORTED", "reason_short": "The supplied evidence directly supports the claim."} for item in request.items]
        elif request.stage == "baseline_theme_alignment":
            rows = [{
                "item_id": item["item_id"],
                "verdict": "RECOVERED" if index < 6 else "NOT_RECOVERED",
                "matched_rle_ids": ["RLE-01"] if index < 6 else [],
                "reason_short": "Fixture semantic alignment.",
            } for index, item in enumerate(request.items)]
        else:
            raise AssertionError(request.stage)
        return StructuredResponse(
            rows=rows, returned_model=request.model_id, input_tokens=100,
            output_tokens=50, reasoning_tokens=25, estimated_cost_usd=0.01,
        )


class SynthesisExperimentTests(unittest.TestCase):
    def test_gemini_synthesis_schema_is_flat_and_preserves_rle_contract(self):
        schema = synthesis_response_schema()
        array = schema["properties"]["classifications"]
        self.assertEqual((array["minItems"], array["maxItems"]), (8, 12))
        self.assertIn("rle_id", array["items"]["properties"])
        self.assertIn("supporting_evidence_ids", array["items"]["properties"])
        self.assertNotIn("rles", array["items"]["properties"])

        api_schema = synthesis_api_response_schema()
        api_text = str(api_schema)
        self.assertNotIn("minItems", api_text)
        self.assertNotIn("maxItems", api_text)
        self.assertNotIn("additionalProperties", api_text)
        self.assertIn("supporting_evidence_ids", api_schema["properties"]["classifications"]["items"]["properties"])

    def test_authoritative_sol_corpus_and_report_b_lineage(self):
        evidence = load_evidence(CORPUS)
        baseline = parse_report_b(REPORT)
        self.assertEqual(len(evidence), 232)
        self.assertEqual(len(baseline), 9)
        known = {row["evidence_id"] for row in evidence}
        self.assertTrue(all(set(theme["supporting_evidence_ids"]) <= known for theme in baseline))
        self.assertLess(projected_max_sol_synthesis_cost(CORPUS), 3.0)

    def test_fabricated_evidence_id_is_detected(self):
        rows = load_evidence(CORPUS)
        evidence = {row["evidence_id"]: row for row in rows}
        ids = list(evidence)[:4]
        synthesis = {
            "rles": [{
                "rle_id": "RLE-01", "title": "Pattern", "what_happens": "A situation recurs.",
                "underlying_tension": "One need conflicts with another.", "human_tension": "People feel torn.",
                "supporting_evidence_ids": [*ids, "AI-FABRICATED0000000000"],
                "representative_evidence_ids": ids[:2], "contrasting_evidence_ids": [],
            }], "corpus_notes": [],
        }
        result = validate_synthesis(synthesis, evidence)
        self.assertEqual(result["fabricated_evidence_ids"], ["AI-FABRICATED0000000000"])
        self.assertLess(result["evidence_id_validity_percent"], 100)

    def test_verification_removes_bad_relationship_and_collapses(self):
        rows = load_evidence(CORPUS)
        evidence = {row["evidence_id"]: row for row in rows}
        ids = list(evidence)[:4]
        rles = [{
            "rle_id": "RLE-01", "title": "Pattern", "what_happens": "Situation",
            "underlying_tension": "Tension", "human_tension": "Human tension",
            "supporting_evidence_ids": ids, "representative_evidence_ids": ids[:2],
            "contrasting_evidence_ids": [],
        }]
        relations = relation_items(rles, evidence)
        verdicts = [{"item_id": row["item_id"], "verdict": "SUPPORTED" if index == 0 else "NOT_SUPPORTED", "reason_short": "fixture"} for index, row in enumerate(relations)]
        result = apply_verification(rles, relations, verdicts, evidence)[0]
        self.assertEqual(len(result["removed_not_supported_evidence_ids"]), 3)
        self.assertTrue(result["collapsed"])

    def test_complete_mock_experiment_outputs_blinded_versions(self):
        evidence = load_evidence(CORPUS)
        transport = FixtureTransport(evidence)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            result = run_experiment(corpus_path=CORPUS, report_b_path=REPORT, output_dir=output, transport=transport)
            self.assertEqual(result["status"], "COMPLETED_PENDING_BLIND_REVIEW")
            self.assertTrue((output / "VERSION_A.md").exists())
            self.assertTrue((output / "VERSION_B.md").exists())
            self.assertTrue((output / "admin" / "secret_mapping.json").exists())
            self.assertTrue((output / "reviewer_rubric.md").exists())
            self.assertEqual(result["metrics"]["semantic_relationships_evaluated"], 32)
            self.assertTrue(result["metrics"]["criteria"]["theme_recall"])
            self.assertIsNone(result["metrics"]["criteria"]["blind_preference"])
            self.assertEqual([request.stage for request in transport.requests], [
                "direct_rle_synthesis", "rle_evidence_verification",
                "rle_evidence_verification", "baseline_theme_alignment",
            ])
            synthesis_request = transport.requests[0]
            self.assertEqual(
                synthesis_request.schema["properties"]["classifications"]["items"],
                synthesis_api_response_schema()["properties"]["classifications"]["items"],
            )

    def test_sol_synthesis_keeps_gemini_as_fixed_verifier(self):
        evidence = load_evidence(CORPUS)
        sol_transport = FixtureTransport(evidence)
        gemini_transport = FixtureTransport(evidence)
        sol_profile = {
            "profile_id": "openai_medium",
            "parameters": {"reasoning_effort": "medium", "text_verbosity": "low"},
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "sol"
            result = run_experiment(
                corpus_path=CORPUS, report_b_path=REPORT, output_dir=output,
                synthesis_transport=sol_transport,
                verifier_transport=gemini_transport,
                synthesis_provider="openai", synthesis_model="gpt-5.6-sol",
                synthesis_profile=sol_profile,
                synthesis_api_schema_override=synthesis_response_schema(),
                synthesis_spend_ceiling_usd=3.0,
                version_labels=("VERSION_C", "VERSION_D"),
            )
            self.assertEqual(result["status"], "COMPLETED_PENDING_BLIND_REVIEW")
            self.assertEqual(len(sol_transport.requests), 1)
            self.assertEqual(sol_transport.requests[0].provider_id, "openai")
            self.assertEqual(sol_transport.requests[0].model_id, "gpt-5.6-sol")
            self.assertEqual(sol_transport.requests[0].operating_profile, sol_profile)
            sol_schema = sol_transport.requests[0].schema
            self.assertFalse(sol_schema["additionalProperties"])
            self.assertEqual(
                sol_schema["properties"]["classifications"]["minItems"], 8
            )
            self.assertEqual(
                [request.provider_id for request in gemini_transport.requests],
                ["google_gemini", "google_gemini", "google_gemini"],
            )
            self.assertTrue((output / "VERSION_C.md").exists())
            self.assertTrue((output / "VERSION_D.md").exists())
            rubric = (output / "reviewer_rubric.md").read_text(encoding="utf-8")
            self.assertIn("VERSION C", rubric)
            self.assertIn("VERSION D", rubric)


if __name__ == "__main__":
    unittest.main()
