"""Focused checks for Messaging Gap prompt v2 and its approved loading card (2026-09-14)."""
import unittest
from unittest.mock import patch

from audience_intelligence.app import downstream, workspace_views


class GapPromptV2Tests(unittest.TestCase):
    def test_version_and_scope_rules(self):
        prompt = downstream.PROMPTS["LANGUAGE_GAP"]
        self.assertEqual(downstream.GAP_PROMPT_VERSION, "messaging-gap-v4-2026-09-15")
        self.assertEqual(downstream.GAP_PROMPT_VERSION_V3, "messaging-gap-v3-2026-09-14")
        for rule in ("not addressed in the supplied messages",
                     "Consider all supplied Findings", "do not vary choices for their own sake"):
            self.assertIn(rule, prompt)

    def test_writing_standards_are_explicit_not_a_persona(self):
        prompt = downstream.PROMPTS["LANGUAGE_GAP"]
        self.assertNotIn("Act as a senior", prompt)
        for standard in ("finished brand copy", "`where`", "brand_inputs.response", "clichés",
                         "corporate jargon", "Make no promise of results", "medical",
                         "never state a company capability"):
            self.assertIn(standard, prompt)

    def test_enforced_output_rules_are_unchanged(self):
        prompt = downstream.PROMPTS["LANGUAGE_GAP"]
        for rule in ("CHARACTER FOR CHARACTER", "between 8 and 25 words and at most 160 characters",
                     "cite exactly ONE `finding_ids` entry", "'Not mentioned in what you shared'"):
            self.assertIn(rule, prompt)
        self.assertNotEqual(downstream.PROMPTS["HOOK"], prompt)


class GapLoadingCardTests(unittest.TestCase):
    row = {"id": "dsg_" + "a" * 32, "started_at": "2026-09-14T11:00:00Z", "status": "GENERATING"}
    project = {"id": "prj_" + "b" * 20, "downstream_outputs": {"LANGUAGE_GAP": [row]}}

    def test_messaging_gap_uses_the_native_card_without_timer_copy(self):
        with patch.object(workspace_views, "_project_header", return_value=""):
            html = workspace_views._live_language_gap(self.project, "csrf", None)
        self.assertIn('class="card gen-wait-card" role="status"', html)
        self.assertIn("Reviewing your brand messages", html)
        self.assertIn("Comparing your messaging with the audience findings. This may take a moment.", html)
        self.assertIn("data-generation-card", html)
        for forbidden in ("seconds", "%", "Still generating", "<form"):
            self.assertNotIn(forbidden, html)

    def test_hooks_and_brief_share_the_same_card(self):
        with patch.object(workspace_views, "_project_header", return_value=""):
            hooks = workspace_views._live_generation_state(self.project, "hooks", "hooks", self.row)
            brief = workspace_views._live_generation_state(self.project, "marketing-brief", "Marketing Brief", self.row)
        self.assertIn("Creating your hooks", hooks)
        self.assertIn("Turning audience findings into hooks for your chosen format. This may take a moment.", hooks)
        self.assertIn("Preparing your marketing brief", brief)
        self.assertIn("Bringing your audience findings and campaign inputs together. This may take a moment.", brief)
        for html in (hooks, brief):
            self.assertIn('class="card gen-wait-card" role="status"', html)
            self.assertIn("data-generation-label=", html)
            self.assertNotIn("Generating your", html)

    def test_stylesheet_token_was_bumped_with_the_css_change(self):
        self.assertIn("approved-v22-progress-target-reached", workspace_views._layout("t", "", nav=False))


if __name__ == "__main__":
    unittest.main()
