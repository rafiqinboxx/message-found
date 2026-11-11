"""Messaging Gap v4, Hooks v5 and the labelled downstream context (2026-09-15). Offline; no provider calls."""
import hashlib
import json
import unittest

from audience_intelligence.app import downstream as D

FINDING = {"id": "fnd_a", "ordinal": 5, "title": "Buying can feel hard long before it pays off",
           "summary": "Owners describe years of sacrifice before the benefit becomes clear.",
           "tension": "The promise of ownership should acknowledge the difficult middle years.",
           "evidence": [{"evidence_id": f"AI-{i}", "platform": "YOUTUBE", "source_url": f"https://www.youtube.com/watch?v={i}",
                         "verbatim_text": f"Record {i}: we cut back on holidays for years after buying.", "richness": "HIGH"} for i in range(4)]}
PROJECT = {"id": "prj_x", "company_name": "Casagrand", "topic": "Should I buy a flat or rent it?",
           "target_market": "Not country-specific", "conversations_analyzed": 500, "status": "COMPLETED"}


class WritingContracts(unittest.TestCase):
    def test_saved_contracts_stay_byte_identical(self):
        # prompt_sha256 stored by prj_dbd2ffaa13694ad7a473 Gap v3 and Hooks v4 generations.
        self.assertEqual(hashlib.sha256(D.GAP_PROMPT_V3.encode()).hexdigest(), "b679877efbdad14d0c7ede725a780af7a5a3913fd7ff363e55f9327dbad89fc4")
        self.assertEqual(hashlib.sha256(D.HOOKS_PROMPT_V4.encode()).hexdigest(), "052917d1dd49e9a42d77ea0da790ff42393ea65ddee6a007c779a844702cc4fc")
        self.assertEqual(D.PROMPTS["LANGUAGE_GAP"], D.GAP_PROMPT)
        self.assertEqual(D.PROMPTS["HOOK"], D.HOOKS_PROMPT)

    def test_gap_v4_rewrite_guidance_and_examples_are_style_only(self):
        prompt = D.GAP_PROMPT
        for rule in ("Preserve the original message's purpose", "Connect clearly to what the company actually offers",
                     "No strings of disconnected fragments", "No abstract strategy language",
                     "need not be a question or a social-media hook", "never invent a benefit",
                     "not facts about this company, not mandatory templates, not fixed calls to action and not a restriction",
                     "use only capabilities supported", '"Ready for a home of your',
                     "Where did this month's money go? Start with a clearer picture.",
                     "CHARACTER FOR CHARACTER", "between 8 and 25 words and at most 160 characters"):
            self.assertIn(rule, prompt)
        for example in ("Ready for a home of your own? Explore buying with Casagrand.",
                        "Where did this month's money go? Start with a clearer picture."):
            self.assertTrue(8 <= len(D._words(example)) <= 25 and len(example) <= 160)

    def test_hooks_v5_familiar_language_tense_and_cta_rules(self):
        prompt = D.HOOKS_PROMPT
        for rule in ('"house poor"', '"putting needs first"', "Do not turn past or individual experiences into universal present claims",
                     "Bought a home, but barely have money left each month?", "Buying a home means cutting back. How much is too much?",
                     "Bought your home, but still waiting for it to feel worth it?", "never a topic, fact, template or list",
                     "the product serves any industry", "Never invent a CTA that was not supplied",
                     "REQUIRED_IN_EVERY_HOOK", "1 to 3 `evidence_ids`", "each `text` is 4-14 words"):
            self.assertIn(rule, prompt)
        self.assertNotIn("—", prompt)
        for example in ("Bought a home, but barely have money left each month?", "Bought your home, but still waiting for it to feel worth it?"):
            self.assertTrue(4 <= len(D._words(example)) <= 14 and len(example) <= 90)

    def test_implication_is_labelled_interpretation_for_gap_and_hooks_only(self):
        for kind, inputs in (("HOOK", {"source": 5, "count": 5, "include": "", "avoid": "", "previous_hooks": []}),
                             ("LANGUAGE_GAP", {"messages": [{"text": "A place that you call home", "where": "Website"}], "website": "", "response": ""})):
            pack = D.compact_evidence_pack(PROJECT, [FINDING], kind, inputs)
            finding = pack["findings"][0]
            self.assertEqual(pack["context_contract"], D.DOWNSTREAM_CONTEXT_VERSION)
            self.assertEqual(finding["strategic_implication"], {"text": FINDING["tension"], "basis": "INTERPRETATION"})
            self.assertNotIn("tension", finding); self.assertNotIn("opportunity", finding)
            self.assertEqual(finding["summary"], FINDING["summary"])
            self.assertTrue(all(e["excerpt"].startswith("Record") for e in finding["evidence"]))
            self.assertIn("`strategic_implication` (`basis` INTERPRETATION)", D.PROMPTS[kind])
            item = D.build_request(kind, inputs, pack).items[0]
            self.assertIn("INTERPRETATION", json.dumps(item))
        brief = D.compact_evidence_pack(PROJECT, [FINDING], "MARKETING_BRIEF", {"purpose": "p", "audience": "a", "metrics": "", "use_gap": False})
        self.assertEqual((brief["findings"][0]["tension"], brief["findings"][0]["opportunity"]), (FINDING["tension"], ""))
        self.assertNotIn("context_contract", brief)

    def test_validators_unchanged_for_a_sound_v5_set(self):
        inputs = {"source": 5, "count": 5, "include": "Register now", "avoid": "", "previous_hooks": []}
        pack = D.compact_evidence_pack(PROJECT, [FINDING], "HOOK", inputs)
        texts = ["Bought a home, but barely have money left each month?", "Cut back on holidays to pay the loan?",
                 "Still waiting for your home to feel worth it?", "Skipping trips so the payment clears?", "Wondering when owning gets easier?"]
        result = {"item_id": "live_hooks", "include_mode": "REQUIRED_IN_EVERY_HOOK", "required_phrase": "Register now",
                  "hooks": [{"text": t + " Register now.", "why": "Owners describe cutting back for years after buying.",
                             "finding_id": "fnd_a", "evidence_ids": ["AI-0"]} for t in texts]}
        D.validate_output("HOOK", result, inputs, pack)
        result["hooks"][0]["text"] = "Bought a home, but barely have money left each month?"
        with self.assertRaisesRegex(Exception, "required hook phrase"):
            D.validate_output("HOOK", result, inputs, pack)


if __name__ == "__main__":
    unittest.main()
