"""Country-free qualification for NEW runs (V5); historical V4 wording and semantics stay frozen."""
import re, unittest
from audience_intelligence import country_free as CF
from audience_intelligence.qualification import VERSION_V4, VERSION_V5, qualifies, instructions_for, schema_for
from audience_intelligence.production.provider_contract import COMMENT_INSTRUCTIONS, PLAN_INSTRUCTIONS
from audience_intelligence.x_diagnostic.classifier import X_CLASSIFICATION_INSTRUCTIONS
from audience_intelligence.app.live_integration import SHARED_PROMPT, _qualified_market
from audience_intelligence.app import private_product

INDIA = r"India|Indian|Hindi|Hinglish|Tamil|Marathi"
TEXT = "Living in Toronto, I cut portions and the scale still did not move for weeks."


def dims(**over):
    base = dict(topic_match="MATCH", lived_experience="CONCRETE", promotion="NONE", experience_basis="SPEAKER_EXPERIENCE",
                experience_quote="I cut portions and the scale still did not move", relationship_quote="")
    base.update(over)
    return base


class CountryFreeTests(unittest.TestCase):
    def test_new_run_prompts_have_no_india_specific_wording_and_history_is_frozen(self):
        for base, derive in ((COMMENT_INSTRUCTIONS, CF.comment_instructions), (PLAN_INSTRUCTIONS, CF.plan_instructions),
                             (X_CLASSIFICATION_INSTRUCTIONS, CF.x_instructions), (SHARED_PROMPT, CF.shared_prompt)):
            self.assertIs(derive(base, VERSION_V4), base)
            self.assertFalse(re.search(INDIA, derive(base, VERSION_V5)))
        self.assertFalse(re.search(INDIA, instructions_for(VERSION_V5)))
        self.assertTrue(re.search(INDIA, instructions_for(VERSION_V4)))

    def test_location_never_decides_eligibility(self):
        self.assertTrue(qualifies(dims(), "PRIMARY", TEXT, version=VERSION_V5))
        self.assertEqual(_qualified_market(dims(), version=VERSION_V5, text=TEXT), "ELIGIBLE")
        self.assertNotIn("experience_market", schema_for(VERSION_V5)["properties"])

    def test_experience_rules_still_apply(self):
        self.assertFalse(qualifies(dims(experience_basis="THIRD_PARTY_ACCOUNT"), "PRIMARY", TEXT, version=VERSION_V5))
        self.assertFalse(qualifies(dims(promotion="SOLICITATION"), "PRIMARY", TEXT, version=VERSION_V5))
        self.assertFalse(qualifies(dims(experience_quote="not in the text"), "PRIMARY", TEXT, version=VERSION_V5))
        self.assertFalse(qualifies(dims(), "SECONDARY", TEXT, version=VERSION_V5))

    def test_owner_profile_selects_v5_with_even_targets(self):
        import json
        from decimal import Decimal
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        template = json.loads((root / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
        cfg = private_product.profile(template, Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
        # New owner runs: country-free V6 contract (2026-09-15), admitted under V7 whitespace-tolerant quotes; V5 stays for history.
        self.assertEqual((cfg["qualification"]["version"], cfg["qualification"]["market_policy"]), ("qualified-experience-v7", "country-independent-v7"))
        self.assertEqual(cfg["allocation"], {"YOUTUBE": 250, "X": 250})
        self.assertTrue(cfg.get("company_understanding"))


if __name__ == "__main__":
    unittest.main()
