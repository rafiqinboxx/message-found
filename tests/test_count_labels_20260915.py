"""Screened / qualified count labels (2026-09-15, authorised display change). Underlying sets unchanged."""
import unittest

from audience_intelligence.app.workspace_views import _evidence_library, _new_research_page, _project_header
from tests.test_evidence_sets_20260915 import project


class CountLabels(unittest.TestCase):
    def test_screened_projects_say_screened_and_qualified(self):
        p = project()
        header = _project_header(p, "evidence")
        self.assertIn("Conversations screened", header); self.assertNotIn("Conversations analysed", header)
        page = _evidence_library(p, query={"scope": ["all"]})
        self.assertIn("Qualified experiences · 3", page)
        self.assertIn("Qualified experiences (.xlsx)", page)
        self.assertNotIn("All conversations", page)
        self.assertIn("3 qualified first-person experiences from 6 screened conversations.", page)

    def test_projects_without_a_screened_depth_contract_keep_their_meaning(self):
        p = project(); p.pop("screened_evidence"); p["qualification_measures"] = None; p["depth_contract"] = None
        self.assertIn("Conversations analysed", _project_header(p, "evidence"))
        self.assertIn("All analysed conversations · 3", _evidence_library(p, query={"scope": ["all"]}))

    def test_owner_depth_cards_say_conversations_screened_demo_cards_unchanged(self):
        founder = {"version": "private-owner-v1"}
        owner = _new_research_page("csrf", founder=founder, user={"role": "ADMIN"})
        self.assertEqual(owner.count('<span class="depth-sub">conversations screened</span>'), 3)
        self.assertIn("40 credits · 45 min", owner)
        demo = _new_research_page("csrf")
        self.assertIn('<span class="depth-sub">public conversations</span>', demo)
        self.assertNotIn("conversations screened", demo)


if __name__ == "__main__":
    unittest.main()
