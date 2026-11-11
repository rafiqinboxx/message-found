"""Qualification contract v6 (2026-09-15): intentions, praise and membership fail; stated short experiences pass.

Fixtures supply the labels a model would return. They exercise the real admission code (`qualifies`) and the real
prompt/schema contracts; they do NOT show that a model will label records this way. Record texts marked `saved:` are
copied from prj_6b0e8b1b204b4097aa35 (V5), where each was admitted.
"""
import unittest

from audience_intelligence import qualification as Q
from audience_intelligence.country_free import comment_instructions, x_instructions
from audience_intelligence.production.provider_contract import COMMENT_INSTRUCTIONS, validate_schema
from audience_intelligence.x_diagnostic.classifier import X_CLASSIFICATION_INSTRUCTIONS


def v5_labels(quote, **changes):
    return dict(dict(topic_match="MATCH", lived_experience="CONCRETE", promotion="NONE", experience_basis="SPEAKER_EXPERIENCE",
                     experience_quote=quote, relationship_quote=""), **changes)


def v6_labels(quote, experience_type, experience_source="STATED_IN_TEXT", **changes):
    return dict(v5_labels(quote, **changes), experience_type=experience_type, experience_source=experience_source)


WEAK = {  # saved V5 admissions that must fail V6
    "saved: I am going to follow 😊": ("I am going to follow 😊", "INTENTION_OR_PLAN", "CONTEXT_ONLY"),
    "saved: I will try my best....😊": ("I will try my best....😊", "INTENTION_OR_PLAN", "CONTEXT_ONLY"),
    "saved: I’m on my I’m wow journey. Fingers crossed. Hope for the best.": ("I’m on my I’m wow journey. Fingers crossed. Hope for the best.", "MEMBERSHIP_OR_FOLLOWING", "CONTEXT_ONLY"),
    "saved: I'm also in my I am wow journey ❤": ("I'm also in my I am wow journey ❤", "MEMBERSHIP_OR_FOLLOWING", "ABSENT"),
    "non-health: Starting my Spanish course tomorrow, wish me luck!": ("Starting my Spanish course tomorrow", "INTENTION_OR_PLAN", "STATED_IN_TEXT"),
    "non-health: Great video, you explained it so well": ("Great video, you explained it so well", "PRAISE_OR_ENCOURAGEMENT", "ABSENT"),
}
GENUINE = {  # stated first-person experiences, including very short ones
    "saved: Mera 8 din me 1 kg weight km hua hai...but I am happy ❤": ("Mera 8 din me 1 kg weight km hua hai", "OUTCOME"),
    "saved: Diet ve le rahe hu par 5 kg he loss huaa": ("Diet ve le rahe hu par 5 kg he loss huaa", "OUTCOME"),
    "saved: I started my egg diet today. \nStarting weight 67.4": ("I started my egg diet today.", "ACTION_TAKEN"),
    "saved: 週末になると気が緩み、過食や外食してしまうのが悩みです😭": ("週末になると気が緩み、過食や外食してしまうのが悩みです", "STRUGGLE"),
    "non-health: Missed the last bus again and walked home in the rain": ("Missed the last bus again and walked home in the rain", "STRUGGLE"),
    "non-health: Three months into night shifts and I barely see my kids": ("Three months into night shifts and I barely see my kids", "ONGOING_EXPERIENCE"),
}


def text_of(key):
    return key.split(": ", 1)[1]


class AdmissionV6(unittest.TestCase):
    def test_saved_weak_admissions_passed_v5_and_fail_v6(self):
        for key, (quote, kind, source) in WEAK.items():
            with self.subTest(key):
                text = text_of(key)
                if key.startswith("saved:"):  # these were admitted under V5 with CONCRETE labels
                    self.assertTrue(Q.qualifies(v5_labels(quote), "PRIMARY", text, version=Q.VERSION_V5))
                self.assertFalse(Q.qualifies(v6_labels(quote, kind, source), "PRIMARY", text, version=Q.VERSION_V6))

    def test_even_a_concrete_label_cannot_admit_context_only_or_non_experience_types(self):
        text = "I am going to follow 😊"
        self.assertFalse(Q.qualifies(v6_labels(text, "ACTION_TAKEN", "CONTEXT_ONLY"), "PRIMARY", text, version=Q.VERSION_V6))
        self.assertFalse(Q.qualifies(v6_labels(text, "INTENTION_OR_PLAN", "STATED_IN_TEXT"), "PRIMARY", text, version=Q.VERSION_V6))

    def test_genuine_short_experiences_pass(self):
        for key, (quote, kind) in GENUINE.items():
            with self.subTest(key):
                self.assertTrue(Q.qualifies(v6_labels(quote, kind), "PRIMARY", text_of(key), version=Q.VERSION_V6))

    def test_existing_v5_checks_still_apply(self):
        text = "Missed the last bus again and walked home in the rain"
        ok = v6_labels(text, "STRUGGLE")
        self.assertTrue(Q.qualifies(ok, "PRIMARY", text, version=Q.VERSION_V6))
        for label, labels, relevance in (
                ("quote not in record", dict(ok, experience_quote="walked home in the snow"), "PRIMARY"),
                ("third party", dict(ok, experience_basis="THIRD_PARTY_ACCOUNT"), "PRIMARY"),
                ("solicitation", dict(ok, promotion="SOLICITATION"), "PRIMARY"),
                ("not concrete", dict(ok, lived_experience="NONE"), "PRIMARY"),
                ("secondary relevance", ok, "SECONDARY"),
                ("observation without quoted relationship", dict(ok, experience_basis="PERSONAL_OBSERVATION"), "PRIMARY")):
            with self.subTest(label):
                self.assertFalse(Q.qualifies(labels, relevance, text, version=Q.VERSION_V6))
        with self.assertRaises(Exception):  # V6 admission requires the V6 fields
            Q.qualifies(v5_labels(text), "PRIMARY", text, version=Q.VERSION_V6)

    def test_no_length_keyword_or_channel_rules_in_admission_code(self):
        import inspect
        source = inspect.getsource(Q.qualifies).split("if version == VERSION_V5")[0]
        for forbidden in ("len(", "channel", "follow", "journey", "casefold", "lower("):
            self.assertNotIn(forbidden, source)


class ContractV6(unittest.TestCase):
    def test_prompt_wording_and_schema(self):
        text = Q.instructions_for(Q.VERSION_V6)
        for rule in ("A decision counts only\nwhen the record says it has been acted on", "I'm going to follow this",
                     "I will try my best", "can never\nsupply an action, struggle or outcome", "Brevity is never a reason to reject",
                     "STATED_IN_TEXT"):
            self.assertIn(rule, text)
        self.assertNotIn("attempt, decision, outcome", text)
        self.assertEqual(Q.schema_for(Q.VERSION_V6)["required"][-2:], ["experience_type", "experience_source"])
        validate_schema(v6_labels("x", "OUTCOME"), Q.SCHEMA_V6)

    def test_historical_contracts_unchanged(self):
        self.assertIn("CONCRETE means an actual personal attempt, decision, outcome", Q.INSTRUCTIONS_V5)
        self.assertNotIn("experience_type", Q.SCHEMA_V5["properties"])
        v5_comment = comment_instructions(COMMENT_INSTRUCTIONS, Q.VERSION_V5)
        self.assertIn("Context must not manufacture an experience.", v5_comment)
        self.assertIn("Context must not supply an experience the comment does not state.",
                      comment_instructions(COMMENT_INSTRUCTIONS, Q.VERSION_V6))
        self.assertEqual(Q.version_for({}), Q.VERSION)

    def test_x_shares_the_same_admission_meaning(self):
        from audience_intelligence.qualification import item_schema
        from audience_intelligence.x_diagnostic.classifier import X_CLASSIFICATION_ITEM
        schema = item_schema(X_CLASSIFICATION_ITEM, True, Q.VERSION_V6)
        self.assertIn("experience_source", schema["properties"]["qualification"]["properties"])
        # X classification wording keeps its country-free derivation; the shared V6 block carries the new meaning.
        self.assertEqual(x_instructions(X_CLASSIFICATION_INSTRUCTIONS, Q.VERSION_V6), x_instructions(X_CLASSIFICATION_INSTRUCTIONS, Q.VERSION_V5))

    def test_new_owner_runs_select_v6_contract_under_v7_admission(self):
        import json
        from decimal import Decimal
        from pathlib import Path
        from audience_intelligence.app import private_product
        root = Path(__file__).resolve().parents[1]
        template = json.loads((root / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
        cfg = private_product.profile(template, Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
        # 2026-09-15: new runs use V7 (V6 prompt/schema, whitespace-tolerant quote admission).
        self.assertEqual((cfg["qualification"]["version"], cfg["qualification"]["market_policy"]), (Q.VERSION_V7, Q.MARKET_POLICY_V7))
        self.assertEqual((Q.instructions_for(cfg["qualification"]["version"]), Q.schema_for(cfg["qualification"]["version"])), (Q.INSTRUCTIONS_V6, Q.SCHEMA_V6))
        self.assertTrue(Q.enabled(cfg))


if __name__ == "__main__":
    unittest.main()
