"""The Marketing Brief evidence appendix is application-derived from section citations (2026-09-14)."""
import unittest
from audience_intelligence.app import downstream as DS

PACK = {"project_id": "p", "findings": [
    {"finding_id": "f1", "evidence": [{"evidence_id": "X-1"}, {"evidence_id": "X-2"}, {"evidence_id": "AI-3"}]}]}


def brief(appendix, section_evidence=(("X-2",), (), ("X-1", "X-2"))):
    return {"item_id": "live_marketing_brief", "appendix_evidence_ids": list(appendix),
            "sections": [{"number": n, "finding_ids": ["f1"] if ids else [], "evidence_ids": list(ids)}
                         for n, ids in enumerate(section_evidence, 1)]}


class BriefAppendix(unittest.TestCase):
    def test_uncited_owned_record_is_dropped_and_order_follows_citations(self):
        # The live failure: a supplied record listed in the appendix but cited by no section.
        result, change = DS.derive_brief_appendix(brief(["X-1", "X-2", "AI-3"]), PACK)
        self.assertEqual(result["appendix_evidence_ids"], ["X-2", "X-1"])
        self.assertEqual(change, {"dropped_uncited": ["AI-3"], "added_cited": []})

    def test_missing_cited_record_is_added(self):
        result, change = DS.derive_brief_appendix(brief(["X-1"]), PACK)
        self.assertEqual(result["appendix_evidence_ids"], ["X-2", "X-1"])
        self.assertEqual(change["added_cited"], ["X-2"])

    def test_foreign_appendix_id_is_not_repaired(self):
        result, change = DS.derive_brief_appendix(brief(["X-1", "X-2", "X-FOREIGN"]), PACK)
        self.assertEqual(result["appendix_evidence_ids"], ["X-1", "X-2", "X-FOREIGN"])
        self.assertEqual(change, {"dropped_uncited": [], "added_cited": []})

    def test_section_citations_are_unchanged(self):
        original = brief(["X-1", "X-2", "AI-3"])
        result, _ = DS.derive_brief_appendix(original, PACK)
        self.assertEqual(result["sections"], original["sections"])
        self.assertEqual(original["appendix_evidence_ids"], ["X-1", "X-2", "AI-3"])  # input not mutated

    def test_validator_still_requires_exact_appendix(self):
        source = open(DS.__file__, encoding="utf-8").read()
        self.assertIn('set(appendix) != used_evidence:\n            raise SafetyError("evidence appendix mismatch")', source)
        self.assertIn("result, change = derive_brief_appendix(result, pack)", source)


if __name__ == "__main__":
    unittest.main()
