"""Simplified customer flow and synthesis contract v2 (Rafiq, 2026-09-15). Offline; no provider calls.

New owner submissions: company understanding -> screening -> qualification v7 -> synthesis v2 with validated citations ->
results -> downstream. The post-synthesis support check is internal evaluation only and does not run automatically.
These tests check configuration, prompt/schema contracts, request builders and capacity. They do not show that the model
will judge support better; only a live run can show that.
"""
import hashlib
import json
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from audience_intelligence.app import live_integration as LI, private_product as PP
from audience_intelligence.app.accounting_shadow import encoded
from audience_intelligence.app.live_safety import MODEL, SafetyError
from audience_intelligence.production.provider_contract import validate_schema
from audience_intelligence.qualification import VERSION_V7, unpack_corpus

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = json.loads((ROOT / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
USER = {"id": "u", "workspace_id": "w"}
NEW = PP.profile(TEMPLATE, Path("/tmp/full_product_test/founder.sqlite3"), USER, 500, Decimal("100"))
HISTORICAL = {k: v for k, v in NEW.items() if k != "synthesis"}  # a saved journey written before v2 has no synthesis key


def corpus(n, text_len=250):
    return [{"project_id": "prj_t", "evidence_id": f"AI-{i:020d}", "platform": "YOUTUBE" if i % 2 else "X", "origin_unit_id": f"v{i % 40}",
             "incident_group": f"yt:{i}", "contributor_id": f"u{i}", "verbatim_text": ("x" * (text_len - 8)) + f"{i:08d}",
             "evidence_basis": "DIRECT", "richness": "MEDIUM", "language": "English", "source_title": "Generic source title",
             "source_timestamp": "2026-08-01T00:00:00Z", "config_version": "live:abc", "model_version": MODEL,
             "classification": "PRIMARY", "market_eligibility": "ELIGIBLE"} for i in range(n)]


def sent_request(config, rows):
    captured = []
    class Captured(Exception):
        pass
    def capture(self, request):
        captured.append(request); raise Captured()
    runtime = SimpleNamespace(config=config, repository=SimpleNamespace(company_understanding=lambda pid: None))
    with mock.patch.object(LI.GuardedSol, "request", capture):
        with unittest.TestCase().assertRaises(Captured):
            LI.SolFindingsProvider(runtime).synthesize(evidence=rows, company_name="Company", sector_context="", topic="A topic",
                                                       target_market="Not country-specific")
    return captured[0]


class NewRunProfile(unittest.TestCase):
    def test_new_runs_use_v7_synthesis_v2_and_no_automatic_support_check(self):
        self.assertEqual(NEW["qualification"]["version"], VERSION_V7)
        self.assertEqual(NEW["synthesis"], {"version": LI.FINDINGS_PROMPT_VERSION_V2})
        self.assertIs(NEW["support_check"]["enabled"], False)
        self.assertEqual(NEW["support_check"]["purpose"], "INTERNAL_EVALUATION_ONLY")
        self.assertEqual(LI.findings_contract(NEW), (LI.FINDINGS_PROMPT_V2, LI.FINDINGS_SCHEMA_V2))

    def test_collection_budget_model_and_limits_are_unchanged(self):
        self.assertEqual(NEW["allocation"], {"YOUTUBE": 250, "X": 250})
        self.assertEqual(NEW["limits"]["microusd"], 100_000_000)
        self.assertEqual(NEW["limits"]["max_output_tokens"], 12000)
        self.assertEqual(NEW["limits"]["requests"], {"SOL": 400, "X": 200, "YOUTUBE": 400})
        self.assertEqual(NEW["prospective_execution"]["synthesis_guarded_bytes"], 360000)
        self.assertEqual(NEW["owner_authorization"]["model"], "gpt-5.6-sol")
        self.assertEqual(sum(NEW["prospective_execution"]["count_stage_shares"].values()), 400)

    def test_support_check_tools_remain_available_for_internal_evaluation(self):
        from audience_intelligence.app import support_check as SC
        self.assertEqual(SC.contract_for(NEW["support_check"]["version"])[0], SC.PROMPT_VERSION)
        for name in ("execute", "review_sheet", "publish_reviewed", "read_review_csv"):
            self.assertTrue(callable(getattr(SC, name)))


class SynthesisContract(unittest.TestCase):
    def test_v1_prompt_and_schema_are_byte_identical_for_historical_runs(self):
        self.assertEqual(hashlib.sha256(LI.FINDINGS_PROMPT.encode()).hexdigest(), "892efacea2e151c2de68128a5ee2e58e9c6b517bb1b58e968478aaa353415d8f")
        self.assertEqual(hashlib.sha256(encoded(LI.FINDINGS_SCHEMA).encode()).hexdigest(), "283ab0adef464e574d1718d83fe515b573952437b78586cf609ddcce10ae13b4")
        self.assertEqual(LI.findings_contract(HISTORICAL), (LI.FINDINGS_PROMPT, LI.FINDINGS_SCHEMA))
        with self.assertRaises(SafetyError):
            LI.findings_contract({"synthesis": {"version": "unknown"}})

    def test_v2_adds_the_evaluation_rules_and_keeps_v1_requirements(self):
        rules = ("judge the whole account in the speaker's own words, not matching", "Keep attribution, negation and meaning",
                 "a denial, a contrast or an exception does not support the opposite claim",
                 "every supporting\n    record must show both", "Advice, opinion, prediction or topic overlap alone does not establish a lived experience",
                 "gives advice\n    and then describes a concrete personal experience may support",
                 "The same record may support more than one finding", "minimum for recurrence, not a target",
                 "Cite every record in the corpus that clearly\n    supports a finding, up to 25 per finding", "Never add a weak record to reach a count")
        for rule in rules:
            self.assertIn(rule, LI.FINDINGS_PROMPT_V2)
            self.assertNotIn(rule, LI.FINDINGS_PROMPT)
        start = LI.FINDINGS_PROMPT_V2.index("\n\nHOW TO JUDGE SUPPORT")
        added = LI.FINDINGS_PROMPT_V2[start:LI.FINDINGS_PROMPT_V2.index("\n\nA finding does NOT need to cite both platforms")]
        self.assertEqual(LI.FINDINGS_PROMPT_V2.replace(added, "", 1), LI.FINDINGS_PROMPT)  # v2 = v1 plus one section
        import re
        for subject in ("casagrand", "rent", "mortgage", "house", "health", "diet", "weight", "india", "hindi"):
            self.assertIsNone(re.search(r"\b" + subject + r"\b", added.lower()), subject)

    def test_v2_schema_bounds_citations_and_v1_validation_is_unchanged(self):
        row = {"title": "t", "summary": "s", "tension": "x", "evidence_ids": [f"AI-{i}" for i in range(25)], "representative_ids": ["AI-0"]}
        validate_schema({"classifications": [row]}, LI.FINDINGS_SCHEMA_V2)
        with self.assertRaises(Exception):
            validate_schema({"classifications": [dict(row, evidence_ids=row["evidence_ids"] + ["AI-25"])]}, LI.FINDINGS_SCHEMA_V2)
        with self.assertRaises(Exception):
            validate_schema({"classifications": [dict(row, evidence_ids=["AI-0", "AI-1"])]}, LI.FINDINGS_SCHEMA_V2)
        validate_schema({"classifications": [dict(row, evidence_ids=row["evidence_ids"] + ["AI-25"])]}, LI.FINDINGS_SCHEMA)
        rows = corpus(5)
        with self.assertRaises(SafetyError):  # fabricated citation still voids the whole response
            LI.validate_support([dict(row, evidence_ids=[rows[0]["evidence_id"], rows[1]["evidence_id"], "AI-invented"], representative_ids=[rows[0]["evidence_id"]])], rows)

    def test_builders_send_the_selected_contract_with_every_record(self):
        rows = corpus(6)
        new, old = sent_request(NEW, rows), sent_request(HISTORICAL, rows)
        self.assertTrue(new.instructions.startswith(LI.FINDINGS_PROMPT_V2) and new.schema is LI.FINDINGS_SCHEMA_V2)
        self.assertTrue(old.instructions.startswith(LI.FINDINGS_PROMPT) and not old.instructions.startswith(LI.FINDINGS_PROMPT_V2))
        self.assertIs(old.schema, LI.FINDINGS_SCHEMA)
        self.assertEqual([r["verbatim_text"] for r in unpack_corpus(new.items[0]["evidence_table"])], [r["verbatim_text"] for r in rows])

    def test_request_and_response_capacity(self):
        est = LI.GuardedSol(SimpleNamespace(config=NEW), "prj_t", "findings")
        guard = NEW["prospective_execution"]["synthesis_guarded_bytes"]
        full_500 = est.estimate_input_tokens(sent_request(NEW, corpus(500, 250)))
        self.assertLess(full_500, guard)  # every one of 500 screened records qualified, ~250 characters each
        self.assertLess(est.estimate_input_tokens(sent_request(NEW, corpus(500, 500))), guard)
        self.assertLess(len(LI.FINDINGS_PROMPT_V2.encode()) - len(LI.FINDINGS_PROMPT.encode()), 1600)
        # Worst-case citation output: 12 findings x 25 IDs of the longest stored form, as JSON, at a conservative 3 chars/token.
        worst = json.dumps({"classifications": [{"title": "t" * 90, "summary": "s" * 260, "tension": "x" * 220,
                                                  "evidence_ids": ["AI-" + "F" * 20] * 25, "representative_ids": ["AI-" + "F" * 20] * 3}] * 12})
        visible_tokens = len(worst) // 3
        observed_reasoning_max = 2678  # largest saved synthesis reasoning (prj_6b0e)
        self.assertLess(visible_tokens + 2 * observed_reasoning_max, NEW["limits"]["max_output_tokens"])


class ReviewedExampleCoverage(unittest.TestCase):
    """Each lesson from internal support reviews maps to explicit v2 wording (contract coverage only, not model behaviour).
    Examples (saved, generic descriptions): a record showing a cost but not the strain a two-part finding claims (#120);
    a political reply whose 'our kids can't afford' lacks a stated relationship (X-9eaf...); advice to get an inspector
    followed by the speaker's own inspection result (AI-0290...); one record rated for three findings (AI-74B5...)."""
    LESSONS = {"two connected claims": "must show both", "attribution": "Keep attribution, negation and meaning",
               "advice then experience": "then describes a concrete personal experience may support",
               "multi-finding": "may support more than one finding", "topic overlap": "topic overlap alone does not establish",
               "comprehensive, bounded": "up to 25 per finding"}

    def test_each_lesson_is_in_the_new_contract(self):
        for lesson, words in self.LESSONS.items():
            with self.subTest(lesson):
                self.assertIn(" ".join(words.split()), " ".join(LI.FINDINGS_PROMPT_V2.split()))


if __name__ == "__main__":
    unittest.main()
