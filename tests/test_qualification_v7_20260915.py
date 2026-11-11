"""Qualification V7 (2026-09-15, approved): V6 contract, whitespace-only quote tolerance for NEW research. Offline."""
import json
import sqlite3
import unittest
from pathlib import Path

from audience_intelligence import country_free as CF
from audience_intelligence import qualification as Q
from audience_intelligence.app import live_integration as L

ROOT = Path(__file__).resolve().parents[1]


def dims(quote, **extra):
    base = dict(topic_match="MATCH", lived_experience="CONCRETE", promotion="PERSONAL_TESTIMONY",
                experience_basis="SPEAKER_EXPERIENCE", experience_quote=quote, relationship_quote="",
                experience_type="OUTCOME", experience_source="STATED_IN_TEXT")
    return {**base, **extra}


class QuoteMatching(unittest.TestCase):
    TEXT = "No matter what happens,  i can always pay for the house.\nPaid the entire mortgage in November 2020."

    def test_double_spaces_and_line_breaks_admit_under_v7_only(self):
        for quote in ("No matter what happens, i can always pay for the house.",               # double space collapsed
                      "pay for the house. Paid the entire mortgage in November 2020.",          # line break collapsed
                      "\ti can always pay for the house.  "):                                  # tab / trailing whitespace
            with self.subTest(quote):
                self.assertTrue(Q.qualifies(dims(quote), "PRIMARY", self.TEXT, version=Q.VERSION_V7))
                self.assertFalse(Q.qualifies(dims(quote), "PRIMARY", self.TEXT, version=Q.VERSION_V6))
        tabs = "I lost my job\tsix months after\r\nbuying the flat."
        self.assertTrue(Q.quote_in_text("I lost my job six months after buying the flat.", tabs, whitespace_normalized=True))

    def test_stitched_altered_and_fuzzy_quotes_still_fail(self):
        text = "I doubt that you spent $5000 a year (I have not).  You did not take into account the tax advantage. My experience is that you need to do both"
        for quote in ("(I have not). My experience is that you need to do both",   # stitched: skips a sentence
                      "I have not.",                                                # changed punctuation
                      "i doubt that you spent $5000 a year",                        # changed case
                      "I doubt you spent $5000 a year",                             # dropped word
                      "I doubt that you spent $5,000 a year",                       # altered number formatting
                      "Idoubt that you spent",                                       # whitespace removed, not collapsed
                      "tax advantages",                                               # changed word
                      "", "   "):
            with self.subTest(quote):
                self.assertFalse(Q.qualifies(dims(quote), "PRIMARY", text, version=Q.VERSION_V7))
        # Exactly the same contiguous words and punctuation, only spacing differs, still passes.
        self.assertTrue(Q.qualifies(dims("(I have not). You did not take into account"), "PRIMARY", text, version=Q.VERSION_V7))

    def test_relationship_quote_uses_the_same_rule_and_other_gates_are_unchanged(self):
        text = "My  mother\nrented for thirty years and was evicted twice."
        observed = dims("rented for thirty years and was evicted twice.", experience_basis="PERSONAL_OBSERVATION", relationship_quote="My mother")
        self.assertTrue(Q.qualifies(observed, "PRIMARY", text, version=Q.VERSION_V7))
        self.assertFalse(Q.qualifies(observed, "PRIMARY", text, version=Q.VERSION_V6))
        for changed in (dict(experience_type="INTENTION_OR_PLAN"), dict(experience_source="CONTEXT_ONLY"), dict(topic_match="EXCLUDED"),
                        dict(promotion="SOLICITATION"), dict(lived_experience="NONE"), dict(experience_basis="THIRD_PARTY_ACCOUNT")):
            with self.subTest(changed):
                self.assertFalse(Q.qualifies(dims("i can always pay for the house.", **changed), "PRIMARY", QuoteMatching.TEXT, version=Q.VERSION_V7))
        self.assertFalse(Q.qualifies(dims("i can always pay for the house."), "SECONDARY", QuoteMatching.TEXT, version=Q.VERSION_V7))

    def test_v5_and_v6_verdicts_are_unchanged(self):
        exact = "i can always pay for the house."
        for version in (Q.VERSION_V5, Q.VERSION_V6):
            d = dims(exact) if version == Q.VERSION_V6 else {k: v for k, v in dims(exact).items() if k in Q.SCHEMA_V5["required"]}
            self.assertTrue(Q.qualifies(d, "PRIMARY", QuoteMatching.TEXT, version=version))
            spaced = {**d, "experience_quote": "No matter what happens, i can always pay"}
            self.assertFalse(Q.qualifies(spaced, "PRIMARY", QuoteMatching.TEXT, version=version))


class Contract(unittest.TestCase):
    def test_v7_sends_the_v6_contract_and_is_registered(self):
        self.assertIs(Q.schema_for(Q.VERSION_V7), Q.SCHEMA_V6)
        self.assertEqual(Q.instructions_for(Q.VERSION_V7), Q.INSTRUCTIONS_V6)
        self.assertTrue(Q.enabled({"qualification": {"version": Q.VERSION_V7, "market_policy": Q.MARKET_POLICY_V7,
                                                     "promotion_policy": Q.PROMOTION_POLICY}}))
        with self.assertRaises(ValueError):
            Q.enabled({"qualification": {"version": Q.VERSION_V7, "market_policy": Q.MARKET_POLICY_V6, "promotion_policy": Q.PROMOTION_POLICY}})
        self.assertEqual(L._country_free_contracts(Q.VERSION_V7), L._country_free_contracts(Q.VERSION_V6))
        self.assertEqual(L._qualified_market({}, version=Q.VERSION_V7), "ELIGIBLE")

    def test_saved_whitespace_only_failures_would_pass_and_saved_decisions_are_untouched(self):
        db = ROOT / "var/live_validation/phase2c_20260908/full_product_founder/founder.sqlite3"
        if not db.exists():
            self.skipTest("founder database not present")
        c = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        rows = {eid: (json.loads(d), json.loads(r), q) for eid, d, r, q in c.execute(
            "SELECT evidence_id, dimensions_json, row_json, qualified FROM screened_experiences WHERE project_id='prj_dbd2ffaa13694ad7a473' "
            "AND evidence_id IN ('X-c5323c8d07e2dcf4bde2','AI-F4365520F9A89564928F','AI-C57DB88D1F1E3394A92B')")}
        for eid, expected in (("X-c5323c8d07e2dcf4bde2", True), ("AI-F4365520F9A89564928F", True), ("AI-C57DB88D1F1E3394A92B", False)):
            d, row, stored_qualified = rows[eid]
            self.assertEqual(stored_qualified, 0)  # historical V6 decision stays as saved
            self.assertFalse(Q.qualifies(d, row["classification"], row["verbatim_text"], version=Q.VERSION_V6))
            self.assertEqual(Q.qualifies(d, row["classification"], row["verbatim_text"], version=Q.VERSION_V7), expected, eid)


if __name__ == "__main__":
    unittest.main()
